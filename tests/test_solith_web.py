import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import solith
import solith_web


class MockResponsesHandler(BaseHTTPRequestHandler):
    calls = 0

    def log_message(self, format, *args):
        return

    def do_POST(self):
        MockResponsesHandler.calls += 1
        response_id = f"mock-response-{MockResponsesHandler.calls}"
        text = f"turn {MockResponsesHandler.calls}"
        response = {
            "id": response_id,
            "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for event in (
            {"type": "response.output_text.delta", "delta": text},
            {"type": "response.completed", "response": response},
        ):
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class SolithWebTests(unittest.TestCase):
    def test_two_messages_complete_and_chat_scrolls(self):
        old_api_url = solith.API_URL
        old_key = os.environ.get("OPENAI_API_KEY")
        old_file = solith_web.WEB_SESSIONS_FILE
        with tempfile.TemporaryDirectory() as temp_dir:
            solith_web.WEB_SESSIONS_FILE = Path(temp_dir) / "sessions.json"
            solith_web.SESSIONS.clear()
            solith_web.PENDING.clear()
            MockResponsesHandler.calls = 0
            api_server = HTTPServer(("127.0.0.1", 0), MockResponsesHandler)
            web_server = HTTPServer(("127.0.0.1", 0), solith_web.SolithHandler)
            api_thread = threading.Thread(target=api_server.serve_forever)
            web_thread = threading.Thread(target=web_server.serve_forever)
            api_thread.start()
            web_thread.start()
            try:
                solith.API_URL = f"http://127.0.0.1:{api_server.server_port}/v1/responses"
                os.environ["OPENAI_API_KEY"] = "test-key"
                config = {"model": "5.6 Luna", "reasoning": "Light", "approval": "deny"}
                first = self.post_chat(web_server.server_port, {"prompt": "first", "config": config})
                self.assertIn(b'"status": "complete"', first)
                session_id = next(iter(solith_web.SESSIONS))
                second = self.post_chat(web_server.server_port, {
                    "session_id": session_id, "prompt": "second", "config": config,
                })
                self.assertIn(b'"status": "complete"', second)
                self.assertEqual(MockResponsesHandler.calls, 2)
                self.assertEqual(len(solith_web.SESSIONS[session_id]["messages"]), 4)
                self.assertIn("min-height:0", solith_web.HTML)
                self.assertIn("overflow-y:auto", solith_web.HTML)
                self.assertIn("function scrollChat()", solith_web.HTML)
                self.assertIn("function showToolCall(call)", solith_web.HTML)
                self.assertIn("function showToolCall(call){assistant=null;", solith_web.HTML)
                self.assertIn("function showPlan(plan){assistant=null;", solith_web.HTML)
                self.assertIn("function showPlan(plan)", solith_web.HTML)
                self.assertIn("function showGoal(goal)", solith_web.HTML)
                self.assertIn("function showSources(sources)", solith_web.HTML)
                self.assertIn("insertBefore(d,x.body)", solith_web.HTML)
                self.assertIn("insertBefore(box,x.body)", solith_web.HTML)
            finally:
                web_server.shutdown()
                api_server.shutdown()
                web_thread.join()
                api_thread.join()
                web_server.server_close()
                api_server.server_close()
                solith.API_URL = old_api_url
                solith_web.WEB_SESSIONS_FILE = old_file
                solith_web.SESSIONS.clear()
                solith_web.SESSIONS.update(solith_web.load_sessions())
                if old_key is None:
                    os.environ.pop("OPENAI_API_KEY", None)
                else:
                    os.environ["OPENAI_API_KEY"] = old_key

    @staticmethod
    def post_chat(port, payload):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("POST", "/api/chat", json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return body


if __name__ == "__main__":
    unittest.main()
