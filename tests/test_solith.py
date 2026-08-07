import io
import os
import tempfile
import unittest
from pathlib import Path

import solith
import solith_builtins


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
        self.assertEqual({tool["name"] for tool in body["tools"]},
                         {"execute_shell", "create_plan", "update_plan", "create_goal",
                          "get_goal", "update_goal", "web_search", "web_fetch"})

    def test_builtin_plan_and_goal_tools_emit_updates(self):
        old_state_file = solith_builtins.STATE_FILE
        with tempfile.TemporaryDirectory() as directory:
            solith_builtins.STATE_FILE = Path(directory) / "state.json"
            plan = solith_builtins.execute("create_plan", {
                "steps": [{"step": "Inspect the repository", "status": "in_progress"},
                           {"step": "Run the tests"}],
            }, "test-session")
            self.assertEqual(plan.events[0]["type"], "plan_update")
            self.assertEqual(plan.events[0]["plan"][0]["status"], "in_progress")
            goal = solith_builtins.execute("create_goal", {
                "objective": "Finish the small test task", "max_steps": 3,
            }, "test-session")
            self.assertEqual(goal.events[0]["goal"]["status"], "active")
            current = solith_builtins.execute("get_goal", {}, "test-session")
            self.assertIn("Finish the small test task", current.output)
            updated = solith_builtins.execute("update_goal", {
                "status": "complete", "explanation": "The tests passed",
            }, "test-session")
            self.assertEqual(updated.events[0]["goal"]["status"], "complete")
        solith_builtins.STATE_FILE = old_state_file

    def test_builtin_html_parsers_extract_text_and_search_results(self):
        document = solith_builtins.DocumentParser()
        document.feed("<html><title>Example</title><script>ignore()</script>"
                      "<h1>Hello</h1><p>Readable text</p><a href='https://example.com'>Link</a></html>")
        self.assertEqual(document.title, "Example")
        self.assertIn("Readable text", document.lines)
        self.assertEqual(document.links[0]["url"], "https://example.com")

        results = solith_builtins.DuckDuckGoParser()
        results.feed("<a class='result__a' href='https://example.com'>Example result</a>"
                     "<div class='result__snippet'>A useful snippet.</div>")
        self.assertEqual(results.results[0]["title"], "Example result")
        self.assertEqual(results.results[0]["url"], "https://example.com")

    def test_builtin_tool_runs_without_shell_approval_and_emits_event(self):
        calls = [{"type": "function_call", "name": "create_plan", "call_id": "plan_1",
                  "arguments": '{"steps":[{"step":"Inspect the code","status":"in_progress"}]}' }]
        responses = [
            {"id": "response-plan", "output": calls},
            {"id": "response-final", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": "plan created"}]}]},
        ]
        original_stream = solith.stream_response
        events = []

        def fake_stream(payload, previous, config, on_event=None):
            return responses.pop(0)

        try:
            with tempfile.TemporaryDirectory() as directory:
                old_state_file = solith_builtins.STATE_FILE
                solith_builtins.STATE_FILE = Path(directory) / "state.json"
                solith.stream_response = fake_stream
                result = solith.run_agent("make a plan", config=solith.AgentConfig(),
                                          on_event=events.append, approve=lambda args: None,
                                          state_key="plan-test")
                solith_builtins.STATE_FILE = old_state_file
            self.assertEqual(result.status, "complete")
            self.assertTrue(any(event["type"] == "plan_update" for event in events))
            self.assertTrue(any(event["type"] == "tool_call" and event["name"] == "create_plan"
                                for event in events))
        finally:
            solith.stream_response = original_stream

    def test_active_goal_continues_until_completed(self):
        responses = [
            {"id": "goal-tools", "output": [{"type": "function_call", "name": "create_goal",
              "call_id": "goal_1", "arguments": '{"objective":"Finish the task","max_steps":3}'}]},
            {"id": "goal-progress", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": "I will continue."}]}]},
            {"id": "goal-complete-tools", "output": [{"type": "function_call", "name": "update_goal",
              "call_id": "goal_2", "arguments": '{"status":"complete","explanation":"done"}'}]},
            {"id": "goal-final", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": "finished"}]}]},
        ]
        original_stream = solith.stream_response
        events = []

        def fake_stream(payload, previous, config, on_event=None):
            return responses.pop(0)

        try:
            with tempfile.TemporaryDirectory() as directory:
                old_state_file = solith_builtins.STATE_FILE
                solith_builtins.STATE_FILE = Path(directory) / "state.json"
                solith.stream_response = fake_stream
                result = solith.run_agent("start", config=solith.AgentConfig(),
                                          on_event=events.append, state_key="goal-test")
                solith_builtins.STATE_FILE = old_state_file
            self.assertEqual(result.status, "complete")
            self.assertTrue(any(event["type"] == "goal_iteration" for event in events))
        finally:
            solith.stream_response = original_stream

    def test_project_tools_are_on_path(self):
        self.assertIn(str(solith.TOOLS_DIR), os.environ["PATH"].split(os.pathsep))

    def test_web_tools_follow_approval_rules(self):
        call = {"type": "function_call", "name": "web_search", "call_id": "web_1",
                "arguments": '{"query":"private project details"}'}
        outputs, decisions, waiting = solith.collect_tool_outputs(
            [call], solith.AgentConfig(), lambda args: None)
        self.assertIsNone(outputs)
        self.assertEqual(decisions, [None])
        self.assertEqual(waiting, 0)
        outputs, decisions, waiting = solith.collect_tool_outputs(
            [call], solith.AgentConfig(), lambda args: False)
        self.assertEqual(outputs[0]["output"], "denied by user")
        self.assertIsNone(waiting)

    def test_builtin_skills_have_metadata(self):
        skills = sorted(solith.BUILTIN_SKILLS_DIR.glob("*/SKILL.md"))
        self.assertEqual([path.parent.name for path in skills],
                         ["goals", "plans", "web-scrape", "web-search"])
        for path in skills:
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"))
            self.assertIn(f"name: {path.parent.name}\n", text)
            self.assertIn("description:", text.split("---\n", 2)[1])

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

    def test_invalid_and_unknown_tool_calls_do_not_reach_shell(self):
        invalid = {"call_id": "invalid", "name": "execute_shell", "arguments": "[]"}
        unknown = {"call_id": "unknown", "name": "run_anything",
                   "arguments": '{"description":"a valid looking description here"}'}
        self.assertEqual(solith.tool_output(invalid, True)["output"],
                         "bad arguments: expected a JSON object")
        self.assertEqual(solith.tool_output(unknown, True)["output"],
                         "unknown tool: run_anything")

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
