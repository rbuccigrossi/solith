import io
import os
import unittest

import solith


class SolithTests(unittest.TestCase):
    def test_defaults_and_request_options(self):
        config = solith.AgentConfig()
        self.assertEqual(config.model, "5.6 Luna")
        self.assertEqual(config.reasoning, "Light")
        self.assertEqual(config.speed, "standard")
        body = solith.request_body("hello", config, "resp_previous")
        self.assertEqual(body["model"], "gpt-5.6-luna")
        self.assertEqual(body["reasoning"]["effort"], "low")
        self.assertEqual(config.speed, "standard")
        self.assertNotIn("speed", body)  # unsupported by the Responses API
        self.assertEqual(body["previous_response_id"], "resp_previous")

    def test_project_tools_are_on_path(self):
        self.assertIn(str(solith.TOOLS_DIR), os.environ["PATH"].split(os.pathsep))

    def test_stream_event_parser(self):
        stream = io.BytesIO(
            b"event: response.output_text.delta\n"
            b"data: {\"type\": \"response.output_text.delta\", \"delta\": \"hi\"}\n\n"
            b"data: [DONE]\n\n"
        )
        events = list(solith.iter_events(stream))
        self.assertEqual(events[0]["delta"], "hi")

    def test_denied_tool_does_not_execute(self):
        call = {
            "call_id": "call_1",
            "arguments": '{"command":"this-command-should-not-run",'
                          '"description":"run a harmless test command now"}',
        }
        result = solith.tool_output(call, False)
        self.assertEqual(result["output"], "denied by user")

    def test_response_helpers(self):
        response = {
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "done"}]},
                       {"type": "reasoning", "summary": [{"type": "summary_text", "text": "checked"}]}]
        }
        self.assertEqual(solith.response_text(response), "done")
        self.assertEqual(solith.reasoning_summary(response), "checked")

    def test_multi_call_approval_resumes_with_every_output(self):
        calls = [
            {"type": "function_call", "call_id": "call_1", "name": "execute_shell",
             "arguments": '{"command":"echo one","description":"run the first harmless command"}'},
            {"type": "function_call", "call_id": "call_2", "name": "execute_shell",
             "arguments": '{"command":"echo two","description":"run the second harmless command"}'},
        ]
        responses = [
            {"id": "response-tools", "output": calls, "usage": {"total_tokens": 10}},
            {"id": "response-final", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": "finished"}]}], "usage": {"total_tokens": 5}},
        ]
        original_stream = solith.stream_response
        requests = []

        def fake_stream(payload, previous, config, on_event=None):
            requests.append((payload, previous))
            return responses.pop(0)

        try:
            solith.stream_response = fake_stream
            result = solith.run_agent(
                "use both tools", config=solith.AgentConfig(),
                approve=lambda args: True if args["command"] == "echo one" else None,
            )
            self.assertEqual(result.status, "approval_required")
            self.assertEqual(result.pending["decisions"], [True, None])
            self.assertEqual(len(requests), 1)

            resumed = dict(result.pending, approved=True)
            result = solith.run_agent("", config=solith.AgentConfig(), resume=resumed,
                                      approve=lambda args: True)
            self.assertEqual(result.status, "complete")
            self.assertEqual([item["call_id"] for item in requests[1][0]], ["call_1", "call_2"])
        finally:
            solith.stream_response = original_stream


if __name__ == "__main__":
    unittest.main()
