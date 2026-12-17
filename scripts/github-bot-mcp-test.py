#!/usr/bin/env python3
"""Tests for github-bot-mcp, the stdio-to-HTTP bridge for the bot MCP server.

Run with:
    python3 scripts/github-bot-mcp-test.py

The tests run the bridge as a subprocess against a fake HTTP MCP endpoint via
GITHUB_MCP_ENDPOINT, so they need neither Docker nor real credentials.
"""

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).with_name("github-bot-mcp")


def request_line(payload):
    return json.dumps(payload, separators=(",", ":"))


def sse_event(payload, event="message"):
    return f"event: {event}\ndata: {request_line(payload)}\n\n"


def send_sse(handler, blocks):
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.end_headers()
    for block in blocks:
        handler.wfile.write(block.encode("utf-8"))
        handler.wfile.flush()


def send_json(handler, status, payload):
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def send_text(handler, status, text):
    body = text.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def send_empty(handler, status):
    handler.send_response(status)
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def send_redirect(handler, status, location):
    handler.send_response(status)
    handler.send_header("Location", location)
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def parse_lines(text):
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def start_fake_server(responder):
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            record = {
                "path": self.path,
                "headers": {
                    key.lower(): value for key, value in self.headers.items()
                },
                "body": json.loads(raw.decode("utf-8")),
            }
            requests.append(record)
            self.record = record
            responder(self, requests)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, requests, thread


def write_token_helper(root):
    counter = root / "mint-count"
    helper = root / "zubot-token"
    helper.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib\n"
        f"counter = pathlib.Path({str(counter)!r})\n"
        "count = int(counter.read_text()) if counter.exists() else 0\n"
        "count += 1\n"
        "counter.write_text(str(count))\n"
        "print(f'ghs_faketoken{count}')\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    return helper, counter


class BridgeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.helper, self.counter = write_token_helper(self.root)
        self.server = None
        self.requests = None
        self.thread = None

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.tmp.cleanup()

    def start_server(self, responder):
        self.server, self.requests, self.thread = start_fake_server(responder)
        port = self.server.server_address[1]
        self.endpoint = f"http://127.0.0.1:{port}/"
        return self.endpoint

    def bridge_env(self, helper=None, path_override=None, extra_env=None, endpoint=True):
        env = os.environ.copy()
        env["ZUBOT_TOKEN_HELPER"] = str(helper or self.helper)
        if endpoint:
            env["GITHUB_MCP_ENDPOINT"] = self.endpoint
        else:
            env.pop("GITHUB_MCP_ENDPOINT", None)
        if path_override is not None:
            env["PATH"] = path_override
        if extra_env:
            env.update(extra_env)
        return env

    def run_bridge(self, lines, helper=None, path_override=None, extra_env=None, endpoint=True):
        env = self.bridge_env(
            helper=helper,
            path_override=path_override,
            extra_env=extra_env,
            endpoint=endpoint,
        )
        return subprocess.run(
            [sys.executable, str(BRIDGE)],
            input="".join(line + "\n" for line in lines),
            text=True,
            capture_output=True,
            env=env,
            timeout=30,
        )


class TokenRelayTests(BridgeTestCase):
    def test_401_refreshes_token_and_retries_request_once(self):
        def responder(handler, requests):
            if len(requests) == 1:
                send_text(handler, 401, "Unauthorized")
            else:
                send_sse(handler, [sse_event({"jsonrpc": "2.0", "id": 7, "result": {}})])

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 7, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(
            self.requests[0]["headers"]["authorization"], "Bearer ghs_faketoken1"
        )
        self.assertEqual(
            self.requests[1]["headers"]["authorization"], "Bearer ghs_faketoken2"
        )
        self.assertEqual(self.requests[0]["body"], self.requests[1]["body"])
        self.assertEqual([item["id"] for item in parse_lines(proc.stdout)], [7])
        self.assertEqual(self.counter.read_text(), "2")

    def test_persistent_401_retries_only_once_and_reports_error(self):
        def responder(handler, requests):
            send_text(handler, 401, "Unauthorized")

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 8, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.counter.read_text(), "2")
        output = parse_lines(proc.stdout)
        self.assertEqual(output[0]["id"], 8)
        self.assertIn("error", output[0])

    def test_each_request_carries_authorization_and_token_is_cached(self):
        def responder(handler, requests):
            request = handler.record["body"]
            send_sse(
                handler,
                [sse_event({"jsonrpc": "2.0", "id": request["id"], "result": {}})],
            )

        self.start_server(responder)
        proc = self.run_bridge(
            [
                request_line({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                request_line({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(
            self.requests[0]["headers"]["authorization"], "Bearer ghs_faketoken1"
        )
        self.assertEqual(
            self.requests[1]["headers"]["authorization"], "Bearer ghs_faketoken1"
        )
        self.assertEqual(self.counter.read_text(), "1")
        self.assertEqual(
            sorted(item["id"] for item in parse_lines(proc.stdout)), [1, 2]
        )

    def test_requests_send_required_http_headers(self):
        def responder(handler, requests):
            send_sse(handler, [sse_event({"jsonrpc": "2.0", "id": 3, "result": {}})])

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 3, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        headers = self.requests[0]["headers"]
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["accept"], "application/json, text/event-stream")
        self.assertEqual(self.requests[0]["path"], "/")

    def test_tool_level_auth_error_is_not_retried(self):
        def responder(handler, requests):
            send_sse(
                handler,
                [
                    sse_event(
                        {
                            "jsonrpc": "2.0",
                            "id": 9,
                            "error": {"code": -32001, "message": "Bad credentials"},
                        }
                    )
                ],
            )

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 9, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.counter.read_text(), "1")
        self.assertEqual(parse_lines(proc.stdout)[0]["error"]["message"], "Bad credentials")


class ProtocolTests(BridgeTestCase):
    def test_initialize_negotiates_protocol_version_for_followup_requests(self):
        def responder(handler, requests):
            message = handler.record["body"]
            if message.get("method") == "initialize":
                send_sse(
                    handler,
                    [
                        sse_event(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "result": {
                                    "capabilities": {"tools": {}},
                                    "protocolVersion": "2025-11-25",
                                    "serverInfo": {
                                        "name": "github-mcp-server",
                                        "version": "v2.3.0",
                                    },
                                },
                            }
                        )
                    ],
                )
            elif message.get("method") == "notifications/initialized":
                send_empty(handler, 202)
            else:
                send_sse(
                    handler,
                    [sse_event({"jsonrpc": "2.0", "id": message["id"], "result": {}})],
                )

        self.start_server(responder)
        proc = self.run_bridge(
            [
                request_line(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "0"},
                        },
                    }
                ),
                request_line({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                request_line({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        methods = [record["body"].get("method") for record in self.requests]
        self.assertEqual(methods[0], "initialize")
        self.assertCountEqual(methods[1:], ["notifications/initialized", "ping"])
        self.assertNotIn("mcp-protocol-version", self.requests[0]["headers"])
        for record in self.requests[1:]:
            self.assertEqual(record["headers"]["mcp-protocol-version"], "2025-11-25")
        self.assertEqual(
            sorted(item["id"] for item in parse_lines(proc.stdout)), [1, 2]
        )

    def test_negotiated_protocol_version_2025_06_18_is_supported(self):
        def responder(handler, requests):
            message = handler.record["body"]
            if message.get("method") == "initialize":
                send_sse(
                    handler,
                    [
                        sse_event(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "result": {
                                    "capabilities": {"tools": {}},
                                    "protocolVersion": "2025-06-18",
                                    "serverInfo": {
                                        "name": "github-mcp-server",
                                        "version": "v2.3.0",
                                    },
                                },
                            }
                        )
                    ],
                )
            else:
                send_sse(
                    handler,
                    [sse_event({"jsonrpc": "2.0", "id": message["id"], "result": {}})],
                )

        self.start_server(responder)
        proc = self.run_bridge(
            [
                request_line(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "0"},
                        },
                    }
                ),
                request_line({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            self.requests[1]["headers"]["mcp-protocol-version"], "2025-06-18"
        )
        self.assertEqual(
            sorted(item["id"] for item in parse_lines(proc.stdout)), [1, 2]
        )


class ResponseForwardingTests(BridgeTestCase):
    def test_application_json_response_is_forwarded_with_id(self):
        payload = {"jsonrpc": "2.0", "id": 11, "result": {"ok": True}}

        def responder(handler, requests):
            send_json(handler, 200, payload)

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 11, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(parse_lines(proc.stdout), [payload])

    def test_sse_multiple_events_and_multiline_data_are_forwarded(self):
        notification = {
            "jsonrpc": "2.0",
            "method": "notifications/message",
            "params": {"level": "info", "data": "working"},
        }

        def responder(handler, requests):
            send_sse(
                handler,
                [
                    sse_event(notification),
                    'event: message\ndata: {"jsonrpc":"2.0","id":12,\ndata: "result":{"ok":true}}\n\n',
                ],
            )

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 12, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = parse_lines(proc.stdout)
        self.assertEqual(len(output), 2)
        self.assertEqual(output[0], notification)
        self.assertEqual(output[1], {"jsonrpc": "2.0", "id": 12, "result": {"ok": True}})

    def test_notification_202_writes_no_output(self):
        def responder(handler, requests):
            send_empty(handler, 202)

        self.start_server(responder)
        proc = self.run_bridge(
            [request_line({"jsonrpc": "2.0", "method": "notifications/initialized"})]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(proc.stdout, "")

    def test_http_json_error_is_forwarded_without_retry(self):
        error = {
            "jsonrpc": "2.0",
            "id": 13,
            "error": {
                "code": -32602,
                "message": 'missing or invalid _meta field "io.modelcontextprotocol/protocolVersion"',
            },
        }

        def responder(handler, requests):
            send_json(handler, 400, error)

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 13, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(parse_lines(proc.stdout), [error])


class TokenHelperTests(BridgeTestCase):
    def test_missing_token_helper_reports_clear_error(self):
        empty_bin = self.root / "empty-bin"
        empty_bin.mkdir()
        env = os.environ.copy()
        env.pop("ZUBOT_TOKEN_HELPER", None)
        env["PATH"] = str(empty_bin)
        env["GITHUB_MCP_ENDPOINT"] = "http://127.0.0.1:9/"
        proc = subprocess.run(
            [sys.executable, str(BRIDGE)],
            input="",
            text=True,
            capture_output=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            proc.stderr.strip(),
            "github-bot-mcp: set ZUBOT_TOKEN_HELPER or put zubot-token on PATH",
        )

    def test_nonexistent_token_helper_override_reports_clear_error(self):
        env = os.environ.copy()
        env["ZUBOT_TOKEN_HELPER"] = str(self.root / "missing-helper")
        env["GITHUB_MCP_ENDPOINT"] = "http://127.0.0.1:9/"
        proc = subprocess.run(
            [sys.executable, str(BRIDGE)],
            input="",
            text=True,
            capture_output=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            proc.stderr.strip(),
            "github-bot-mcp: set ZUBOT_TOKEN_HELPER or put zubot-token on PATH",
        )



    def test_token_helper_stdin_is_devnull_and_does_not_consume_client_frames(self):
        marker = self.root / "helper-stdin"
        helper = self.root / "stdin-token"
        helper.write_text(
            f"#!{sys.executable}\n"
            "import pathlib\n"
            "import sys\n"
            "data = sys.stdin.read()\n"
            f"pathlib.Path({str(marker)!r}).write_text(str(len(data)))\n"
            "print('ghs_stdin_helper')\n",
            encoding="utf-8",
        )
        helper.chmod(0o755)

        def responder(handler, requests):
            message = handler.record["body"]
            send_sse(
                handler,
                [sse_event({"jsonrpc": "2.0", "id": message["id"], "result": {}})],
            )

        self.start_server(responder)
        proc = self.run_bridge(
            [request_line({"jsonrpc": "2.0", "id": 5, "method": "ping"})],
            helper=helper,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(marker.read_text(encoding="utf-8"), "0")
        self.assertEqual(
            self.requests[0]["headers"]["authorization"], "Bearer ghs_stdin_helper"
        )
        self.assertEqual(
            [item["id"] for item in parse_lines(proc.stdout)], [5]
        )


def start_recording_server():
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, format, *args):
            pass

        def _record(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {
                        key.lower(): value for key, value in self.headers.items()
                    },
                    "body": body,
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def do_GET(self):
            self._record()

        def do_POST(self):
            self._record()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    return server, requests, thread, f"http://127.0.0.1:{port}/target"


class RedirectTests(BridgeTestCase):
    def test_redirect_is_refused_and_bearer_is_not_forwarded(self):
        target, target_requests, target_thread, target_url = start_recording_server()
        self.addCleanup(target_thread.join)
        self.addCleanup(target.server_close)
        self.addCleanup(target.shutdown)
        self.assertIsNotNone(target_url)

        def responder(handler, requests):
            send_redirect(handler, 302, target_url)

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 42, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(target_requests, [])
        output = parse_lines(proc.stdout)
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]["id"], 42)
        self.assertEqual(output[0]["error"]["code"], -32603)
        self.assertIn("302", output[0]["error"]["message"])


class MalformedResponseTests(BridgeTestCase):
    def test_empty_2xx_body_for_request_emits_internal_error(self):
        def responder(handler, requests):
            send_empty(handler, 200)

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 21, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = parse_lines(proc.stdout)
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]["id"], 21)
        self.assertEqual(output[0]["error"]["code"], -32603)

    def test_malformed_2xx_body_for_request_emits_internal_error(self):
        def responder(handler, requests):
            send_text(handler, 200, "not-json")

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 22, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = parse_lines(proc.stdout)
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]["id"], 22)
        self.assertEqual(output[0]["error"]["code"], -32603)

    def test_empty_sse_stream_for_request_emits_internal_error(self):
        def responder(handler, requests):
            send_sse(handler, [])

        self.start_server(responder)
        proc = self.run_bridge([request_line({"jsonrpc": "2.0", "id": 23, "method": "ping"})])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = parse_lines(proc.stdout)
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]["id"], 23)
        self.assertEqual(output[0]["error"]["code"], -32603)

    def test_sse_notification_only_stream_for_request_emits_internal_error(self):
        notification = {
            "jsonrpc": "2.0",
            "method": "notifications/message",
            "params": {"level": "info", "data": "working"},
        }

        def responder(handler, requests):
            send_sse(handler, [sse_event(notification)])

        self.start_server(responder)
        proc = self.run_bridge(
            [request_line({"jsonrpc": "2.0", "id": 90, "method": "tools/call"})]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = parse_lines(proc.stdout)
        self.assertEqual(len(output), 2)
        self.assertEqual(output[0], notification)
        self.assertEqual(output[1]["id"], 90)
        self.assertEqual(output[1]["error"]["code"], -32603)

    def test_sse_notification_only_stream_for_notification_emits_no_error(self):
        notification = {
            "jsonrpc": "2.0",
            "method": "notifications/message",
            "params": {"level": "info", "data": "working"},
        }

        def responder(handler, requests):
            send_sse(handler, [sse_event(notification)])

        self.start_server(responder)
        proc = self.run_bridge(
            [
                request_line(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": 90},
                    }
                )
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(parse_lines(proc.stdout), [notification])

    def test_malformed_or_empty_2xx_body_for_notification_is_silent(self):
        def responder(handler, requests):
            message = handler.record["body"]
            if message.get("method") == "notifications/initialized":
                send_text(handler, 200, "not-json")
            else:
                send_empty(handler, 200)

        self.start_server(responder)
        proc = self.run_bridge(
            [
                request_line({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                request_line({"jsonrpc": "2.0", "method": "notifications/cancelled"}),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(self.requests), 2)


class ConcurrencyTests(BridgeTestCase):
    def test_requests_and_notifications_dispatch_concurrently(self):
        canary_seen = threading.Event()
        cancelled_seen = threading.Event()
        outcome = {}

        def responder(handler, requests):
            message = handler.record["body"]
            method = message.get("method")
            request_id = message.get("id")
            if method == "tools/call":
                outcome["canary_before_reply"] = canary_seen.wait(2.0)
                outcome["cancelled_before_reply"] = cancelled_seen.wait(2.0)
                send_sse(
                    handler,
                    [sse_event({"jsonrpc": "2.0", "id": request_id, "result": {"ok": True}})],
                )
            elif request_id == 61:
                canary_seen.set()
                send_sse(
                    handler,
                    [sse_event({"jsonrpc": "2.0", "id": 61, "result": {}})],
                )
            elif method == "notifications/cancelled":
                cancelled_seen.set()
                send_empty(handler, 202)
            else:
                send_empty(handler, 202)

        self.start_server(responder)
        started = time.monotonic()
        proc = self.run_bridge(
            [
                request_line({"jsonrpc": "2.0", "id": 60, "method": "tools/call", "params": {}}),
                request_line({"jsonrpc": "2.0", "id": 61, "method": "ping"}),
                request_line(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": 60},
                    }
                ),
            ]
        )
        elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            outcome,
            {"canary_before_reply": True, "cancelled_before_reply": True},
        )
        self.assertLess(elapsed, 3.0)
        output = parse_lines(proc.stdout)
        self.assertEqual(sorted(item["id"] for item in output), [60, 61])
        methods = {record["body"].get("method") for record in self.requests}
        self.assertIn("notifications/cancelled", methods)

    def test_stalled_request_times_out_without_blocking_other_requests(self):
        def responder(handler, requests):
            message = handler.record["body"]
            request_id = message.get("id")
            if request_id == 70:
                time.sleep(3.0)
                try:
                    send_sse(
                        handler,
                        [sse_event({"jsonrpc": "2.0", "id": 70, "result": {}})],
                    )
                except OSError:
                    pass
            else:
                send_sse(
                    handler,
                    [sse_event({"jsonrpc": "2.0", "id": request_id, "result": {}})],
                )

        self.start_server(responder)
        started = time.monotonic()
        proc = self.run_bridge(
            [
                request_line({"jsonrpc": "2.0", "id": 70, "method": "tools/call"}),
                request_line({"jsonrpc": "2.0", "id": 71, "method": "ping"}),
            ],
            extra_env={"GITHUB_MCP_HTTP_TIMEOUT": "0.5"},
        )
        elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, 2.0)
        output = {item["id"]: item for item in parse_lines(proc.stdout)}
        self.assertEqual(sorted(output), [70, 71])
        self.assertEqual(output[70]["error"]["code"], -32603)
        self.assertIn("result", output[71])


class BrokenPipeTests(BridgeTestCase):
    def test_closed_stdout_exits_zero_silently(self):
        def responder(handler, requests):
            send_sse(
                handler,
                [sse_event({"jsonrpc": "2.0", "id": 41, "result": {}})],
            )

        self.start_server(responder)
        env = self.bridge_env()
        proc = subprocess.Popen(
            [sys.executable, str(BRIDGE)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        proc.stdout.close()
        proc.stdin.write(request_line({"jsonrpc": "2.0", "id": 41, "method": "ping"}) + "\n")
        proc.stdin.close()
        stderr = proc.stderr.read()
        proc.stderr.close()
        returncode = proc.wait(timeout=15)
        self.assertEqual(returncode, 0)
        self.assertEqual(stderr, "")


    def test_closed_stdout_with_open_stdin_exits_promptly(self):
        def responder(handler, requests):
            message = handler.record["body"]
            request_id = message.get("id")
            if request_id == 80:
                time.sleep(5.0)
                try:
                    send_sse(
                        handler,
                        [sse_event({"jsonrpc": "2.0", "id": 80, "result": {}})],
                    )
                except OSError:
                    pass
            else:
                send_sse(
                    handler,
                    [sse_event({"jsonrpc": "2.0", "id": request_id, "result": {}})],
                )

        self.start_server(responder)
        env = self.bridge_env()
        proc = subprocess.Popen(
            [sys.executable, str(BRIDGE)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        proc.stdout.close()
        proc.stdin.write(request_line({"jsonrpc": "2.0", "id": 80, "method": "tools/call"}) + "\n")
        proc.stdin.write(request_line({"jsonrpc": "2.0", "id": 81, "method": "ping"}) + "\n")
        proc.stdin.flush()
        started = time.monotonic()
        try:
            returncode = proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stderr.close()
            self.fail("bridge did not exit promptly after broken pipe")
        elapsed = time.monotonic() - started
        stderr = proc.stderr.read()
        proc.stderr.close()
        proc.stdin.close()
        self.assertEqual(returncode, 0)
        self.assertEqual(stderr, "")
        self.assertLess(elapsed, 1.5)



EXPECTED_CONTAINER_COMMAND = [
    "http",
    "--listen-host",
    "0.0.0.0",
    "--port",
    "8082",
    "--toolsets=issues,pull_requests",
    "--features=mcp_apps_disable_form_deferral",
]


def write_fake_docker(root, state_path, calls_path):
    bin_dir = root / "fakebin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "docker"
    script_text = '''#!/usr/bin/env python3
import json
import os
import pathlib
import sys
import time

state_path = pathlib.Path(__STATE__)
calls_path = pathlib.Path(__CALLS__)
args = sys.argv[1:]
with calls_path.open("a", encoding="utf-8") as handle:
    print(json.dumps(args), file=handle)
sleep = os.environ.get("FAKE_DOCKER_SLEEP")
if sleep:
    time.sleep(float(sleep))
state = {}
if state_path.exists():
    state = json.loads(state_path.read_text(encoding="utf-8"))
container = state.get("container")
if args[:1] == ["inspect"]:
    name = args[-1]
    if not container or container.get("name") != name:
        print("Error response from daemon: No such container: " + name, file=sys.stderr)
        sys.exit(1)
    info = [
        {
            "Name": "/" + name,
            "Config": {
                "Image": container.get("image"),
                "Cmd": container.get("cmd"),
                "Env": container.get("env", []),
            },
            "HostConfig": {"PortBindings": container.get("bindings", {})},
            "State": {"Status": container.get("status")},
        }
    ]
    print(json.dumps(info))
    sys.exit(0)
if args[:1] == ["run"]:
    if container:
        print("Error response from daemon: Conflict", file=sys.stderr)
        sys.exit(1)
    name = None
    mapping = None
    index = 1
    while index < len(args):
        arg = args[index]
        if arg == "-d":
            index += 1
        elif arg == "--name":
            name = args[index + 1]
            index += 2
        elif arg == "-p":
            mapping = args[index + 1]
            index += 2
        else:
            break
    image = args[index]
    cmd = list(args[index + 1 :])
    host_ip, host_port, container_port = mapping.split(":")
    bindings = {
        container_port + "/tcp": [{"HostIp": host_ip, "HostPort": host_port}]
    }
    state["container"] = {
        "name": name,
        "image": image,
        "cmd": cmd,
        "bindings": bindings,
        "status": "running",
        "env": [],
    }
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print("fake-container-id")
    sys.exit(0)
if args[:1] == ["start"]:
    name = args[1]
    if not container or container.get("name") != name:
        print("Error response from daemon: No such container: " + name, file=sys.stderr)
        sys.exit(1)
    container["status"] = "running"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(name)
    sys.exit(0)
print("unsupported fake docker args: " + repr(args), file=sys.stderr)
sys.exit(1)
'''
    script_text = script_text.replace("__STATE__", repr(str(state_path))).replace(
        "__CALLS__", repr(str(calls_path))
    )
    script.write_text(script_text, encoding="utf-8")
    script.chmod(0o755)
    return bin_dir


def matching_container(name, image, port, status="running"):
    return {
        "name": name,
        "image": image,
        "cmd": list(EXPECTED_CONTAINER_COMMAND),
        "bindings": {
            "8082/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]
        },
        "status": status,
        "env": [],
    }


def write_docker_state(state_path, container):
    state_path.write_text(json.dumps({"container": container}), encoding="utf-8")


def read_docker_calls(calls_path):
    if not calls_path.exists():
        return []
    return [
        json.loads(line)
        for line in calls_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def mcp_responder(handler, requests):
    message = handler.record["body"]
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send_sse(
            handler,
            [
                sse_event(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "capabilities": {"tools": {}},
                            "protocolVersion": "2025-11-25",
                            "serverInfo": {
                                "name": "github-mcp-server",
                                "version": "v2.3.0",
                            },
                        },
                    }
                )
            ],
        )
    elif request_id is not None:
        send_sse(
            handler,
            [sse_event({"jsonrpc": "2.0", "id": request_id, "result": {}})],
        )
    else:
        send_empty(handler, 202)


class DockerBridgeTests(BridgeTestCase):
    def setUp(self):
        super().setUp()
        self.docker_state = self.root / "docker-state.json"
        self.docker_calls = self.root / "docker-calls.jsonl"
        self.docker_bin = write_fake_docker(
            self.root, self.docker_state, self.docker_calls
        )
        self.path_override = f"{self.docker_bin}:{os.environ['PATH']}"

    def docker_extra_env(self, **overrides):
        env = {
            "GITHUB_MCP_CONTAINER": "bridge-test",
            "GITHUB_MCP_IMAGE": "example/github-mcp:test",
            "GITHUB_MCP_PORT": str(self.server.server_address[1]),
            "GITHUB_MCP_DOCKER_TIMEOUT": "2",
        }
        env.update(overrides)
        return env

    def test_missing_container_is_created_and_env_overrides_apply(self):
        self.start_server(mcp_responder)
        port = self.server.server_address[1]
        proc = self.run_bridge(
            [request_line({"jsonrpc": "2.0", "id": 1, "method": "ping"})],
            path_override=self.path_override,
            extra_env=self.docker_extra_env(
                GITHUB_MCP_CONTAINER="custom-bridge",
                GITHUB_MCP_IMAGE="example/custom-mcp:test",
            ),
            endpoint=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            [item["id"] for item in parse_lines(proc.stdout)], [1]
        )
        state = json.loads(self.docker_state.read_text(encoding="utf-8"))
        container = state["container"]
        self.assertEqual(container["name"], "custom-bridge")
        self.assertEqual(container["image"], "example/custom-mcp:test")
        self.assertEqual(container["cmd"], EXPECTED_CONTAINER_COMMAND)
        self.assertEqual(
            container["bindings"],
            {
                "8082/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": str(port)}
                ]
            },
        )
        self.assertEqual(container["status"], "running")
        self.assertEqual(container["env"], [])
        calls = read_docker_calls(self.docker_calls)
        self.assertEqual([call[0] for call in calls[:2]], ["inspect", "run"])
        run_args = calls[1]
        self.assertIn("custom-bridge", run_args)
        self.assertIn(f"127.0.0.1:{port}:8082", run_args)
        self.assertIn("example/custom-mcp:test", run_args)
        self.assertNotIn("ghs_faketoken", " ".join(" ".join(call) for call in calls))
        self.assertNotIn(
            "GITHUB_PERSONAL_ACCESS_TOKEN",
            " ".join(" ".join(call) for call in calls),
        )
        ping_requests = [
            record
            for record in self.requests
            if record["body"].get("id") == 1
        ]
        self.assertEqual(len(ping_requests), 1)
        self.assertEqual(
            ping_requests[0]["headers"]["authorization"],
            "Bearer ghs_faketoken1",
        )

    def test_running_container_is_reused(self):
        self.start_server(mcp_responder)
        port = self.server.server_address[1]
        write_docker_state(
            self.docker_state,
            matching_container("bridge-test", "example/github-mcp:test", port),
        )
        proc = self.run_bridge(
            [request_line({"jsonrpc": "2.0", "id": 2, "method": "ping"})],
            path_override=self.path_override,
            extra_env=self.docker_extra_env(),
            endpoint=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            [item["id"] for item in parse_lines(proc.stdout)], [2]
        )
        calls = read_docker_calls(self.docker_calls)
        self.assertTrue(calls)
        self.assertTrue(all(call[:1] == ["inspect"] for call in calls), calls)
        state = json.loads(self.docker_state.read_text(encoding="utf-8"))
        self.assertEqual(state["container"]["status"], "running")

    def test_stopped_container_is_started(self):
        self.start_server(mcp_responder)
        port = self.server.server_address[1]
        write_docker_state(
            self.docker_state,
            matching_container(
                "bridge-test", "example/github-mcp:test", port, status="stopped"
            ),
        )
        proc = self.run_bridge(
            [request_line({"jsonrpc": "2.0", "id": 3, "method": "ping"})],
            path_override=self.path_override,
            extra_env=self.docker_extra_env(),
            endpoint=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            [item["id"] for item in parse_lines(proc.stdout)], [3]
        )
        calls = read_docker_calls(self.docker_calls)
        self.assertEqual(
            [call[0] for call in calls if call[0] in ("run", "start")],
            ["start"],
        )
        state = json.loads(self.docker_state.read_text(encoding="utf-8"))
        self.assertEqual(state["container"]["status"], "running")

    def test_stale_container_config_fails_fast(self):
        port = 45876
        variants = [
            (
                "image",
                lambda container: container.__setitem__(
                    "image", "example/other-mcp:latest"
                ),
            ),
            (
                "port",
                lambda container: container.__setitem__(
                    "bindings",
                    {
                        "8082/tcp": [
                            {"HostIp": "127.0.0.1", "HostPort": "12345"}
                        ]
                    },
                ),
            ),
            (
                "host",
                lambda container: container.__setitem__(
                    "bindings",
                    {
                        "8082/tcp": [
                            {"HostIp": "0.0.0.0", "HostPort": str(port)}
                        ]
                    },
                ),
            ),
            (
                "cmd",
                lambda container: container.__setitem__(
                    "cmd", list(EXPECTED_CONTAINER_COMMAND)[:-1]
                ),
            ),
        ]
        for field, mutate in variants:
            with self.subTest(field=field):
                if self.docker_calls.exists():
                    self.docker_calls.unlink()
                container = matching_container(
                    "stale-bridge", "example/github-mcp:test", port
                )
                mutate(container)
                write_docker_state(self.docker_state, container)
                proc = self.run_bridge(
                    [],
                    path_override=self.path_override,
                    extra_env={
                        "GITHUB_MCP_CONTAINER": "stale-bridge",
                        "GITHUB_MCP_IMAGE": "example/github-mcp:test",
                        "GITHUB_MCP_PORT": str(port),
                        "GITHUB_MCP_DOCKER_TIMEOUT": "2",
                    },
                    endpoint=False,
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn(
                    "does not match expected bridge configuration", proc.stderr
                )
                self.assertIn("docker rm -f stale-bridge", proc.stderr)
                calls = read_docker_calls(self.docker_calls)
                self.assertTrue(calls)
                self.assertTrue(
                    all(call[:1] == ["inspect"] for call in calls), calls
                )

    def test_endpoint_override_skips_docker(self):
        self.start_server(mcp_responder)
        proc = self.run_bridge(
            [request_line({"jsonrpc": "2.0", "id": 4, "method": "ping"})],
            path_override=self.path_override,
            extra_env=self.docker_extra_env(
                GITHUB_MCP_CONTAINER="unused-bridge",
                GITHUB_MCP_IMAGE="example/unused:test",
                GITHUB_MCP_PORT="18082",
            ),
            endpoint=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            [item["id"] for item in parse_lines(proc.stdout)], [4]
        )
        self.assertEqual(read_docker_calls(self.docker_calls), [])

    def test_hung_docker_times_out_with_clear_error(self):
        started = time.monotonic()
        proc = self.run_bridge(
            [],
            path_override=self.path_override,
            extra_env={
                "GITHUB_MCP_CONTAINER": "hung-bridge",
                "GITHUB_MCP_IMAGE": "example/github-mcp:test",
                "GITHUB_MCP_PORT": "45877",
                "GITHUB_MCP_DOCKER_TIMEOUT": "0.2",
                "FAKE_DOCKER_SLEEP": "5",
            },
            endpoint=False,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 1)
        self.assertLess(elapsed, 3.0)
        self.assertIn("timed out", proc.stderr)
        self.assertIn("docker inspect", proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
