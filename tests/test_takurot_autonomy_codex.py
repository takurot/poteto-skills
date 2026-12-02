"""Exercise native Codex dynamic-tool dispatch through a loopback Responses API."""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

SHARED = Path(__file__).resolve().parents[1] / "skills-personal/src/shared"
sys.path.insert(0, str(SHARED))
from autonomy_codex import CodexError, codex_available, run_codex

MODEL = "gpt-5.4-mini"
EDIT_TOOL = {
    "name": "task_edit",
    "description": "Replace a fixture file.",
    "inputSchema": {
        "type": "object", "additionalProperties": False,
        "properties": {"text": {"type": "string"}}, "required": ["text"],
    },
}


@contextmanager
def native_loopback(steps):
    requests = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/responses":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            index = len(requests)
            requests.append(request)
            if index >= len(steps):
                self.send_error(400)
                return
            step = steps[index]
            response = {"id": f"resp_{index}", "object": "response", "model": MODEL, "output": []}
            events = [("response.created", {"response": {**response, "status": "in_progress"}})]
            if step is not None:
                name, arguments = step
                item = {"type": "function_call", "id": f"fc_{index}", "call_id": f"call_{index}",
                        "name": name, "arguments": json.dumps(arguments), "status": "completed"}
                events.extend([
                    ("response.output_item.added", {"output_index": 0,
                     "item": {**item, "arguments": "", "status": "in_progress"}}),
                    ("response.output_item.done", {"output_index": 0, "item": item}),
                ])
                response["output"] = [item]
            events.append(("response.completed", {"response": {**response, "status": "completed"}}))
            body = "".join(
                f"event: {kind}\ndata: {json.dumps({'type': kind, **value})}\n\n"
                for kind, value in events
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join()


class CodexBridgeTests(unittest.TestCase):
    @unittest.skipUnless(not os.environ.get("TAKUROT_OFFLINE_GATE") and codex_available(),
                         "supported native Codex installation required outside the offline gate")
    def test_native_dynamic_tool_dispatch_exposes_no_shell_or_network_tool(self):
        calls = []

        def dispatch(name, arguments):
            calls.append((name, arguments))
            return {"result": "EDITED_FIXTURE"}

        with patch.dict("os.environ", {"GH_TOKEN": "must-not-reach-native-codex"}):
            with native_loopback([("task_edit", {"text": "revised"}), None]) as (url, requests):
                run_codex("Complete the enrolled fixture.", [EDIT_TOOL], dispatch,
                          model=MODEL, fixture_url=url, timeout=15)

        self.assertEqual(calls, [("task_edit", {"text": "revised"})])
        self.assertEqual(len(requests), 2)
        self.assertEqual([(tool["type"], tool.get("name")) for tool in requests[0]["tools"]],
                         [("function", "request_user_input"), ("function", "task_edit")])
        self.assertNotIn("must-not-reach-native-codex", json.dumps(requests))
        outputs = [item for item in requests[1]["input"] if item["type"] == "function_call_output"]
        self.assertTrue(any("EDITED_FIXTURE" in json.dumps(item) for item in outputs))

    @unittest.skipUnless(not os.environ.get("TAKUROT_OFFLINE_GATE") and codex_available(),
                         "supported native Codex installation required outside the offline gate")
    def test_native_advertised_question_cannot_prompt_the_operator(self):
        question = {"questions": [{"id": "additional", "header": "Selection",
                                   "question": "Should the fixture continue?",
                                   "options": [{"label": "Continue", "description": "Keep going"},
                                               {"label": "Stop", "description": "End the run"}]}]}
        with native_loopback([("request_user_input", question), None]) as (url, requests):
            run_codex("Complete the enrolled fixture.", [EDIT_TOOL],
                      lambda *_: self.fail("question dispatched to the task broker"),
                      model=MODEL, fixture_url=url, timeout=15)
        outputs = [item for item in requests[1]["input"] if item["type"] == "function_call_output"]
        self.assertTrue(any("unavailable in Default mode" in json.dumps(item) for item in outputs))

    def test_nonloopback_fixture_is_rejected(self):
        with patch("autonomy_codex._executable", return_value=Path("/usr/bin/false")):
            with self.assertRaisesRegex(CodexError, "loopback"):
                run_codex("fixture", [EDIT_TOOL], lambda *_: {},
                          fixture_url="https://example.invalid")
