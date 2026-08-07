#!/usr/bin/env python3
"""A small, inspectable shell agent backed by the OpenAI Responses API."""

import argparse
import json
import os
import platform
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import solith_builtins

try:
    import readline
except ImportError:  # pragma: no cover - unavailable on some platforms
    readline = None


ROOT_DIR = Path(__file__).resolve().parent
SKILLS_DIR = ROOT_DIR / "skills"
BUILTIN_SKILLS_DIR = SKILLS_DIR / "_builtin"
TOOLS_DIR = ROOT_DIR / "tools"
SESSIONS_FILE = Path(os.getenv("SOLITH_SESSIONS", str(ROOT_DIR / ".solith_sessions.json")))
API_URL = "https://api.openai.com/v1/responses"
API_TIMEOUT = int(os.getenv("SOLITH_API_TIMEOUT", "120"))
DEFAULT_MODEL = "5.6 Luna"
API_MODEL_ALIASES = {"5.6 Luna": "gpt-5.6-luna"}
DEFAULT_REASONING = "Light"
DEFAULT_SPEED = "standard"
DEFAULT_APPROVAL = "ask"
REASONING_LEVELS = ("Light", "Medium", "Heavy")
APPROVAL_MODES = ("ask", "all", "deny")
REASONING_EFFORT = {"Light": "low", "Medium": "medium", "Heavy": "high"}
SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", "venv"}
MAX_STEPS = int(os.getenv("SOLITH_MAX_STEPS", "200"))
MAX_GOAL_ITERATIONS = int(os.getenv("SOLITH_MAX_GOAL_ITERATIONS", "5"))
BUILTIN_TOOL_NAMES = {tool["name"] for tool in solith_builtins.TOOL_SCHEMAS}
APPROVAL_TOOL_NAMES = {"execute_shell", "web_search", "web_fetch"}
KNOWN_TOOL_NAMES = BUILTIN_TOOL_NAMES | {"execute_shell"}
_TTY = sys.stderr.isatty()


def ensure_environment() -> None:
    """Create project-owned extension directories and expose tools to commands."""
    SKILLS_DIR.mkdir(exist_ok=True)
    TOOLS_DIR.mkdir(exist_ok=True)
    tool_path = str(TOOLS_DIR)
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    if tool_path not in path_entries:
        os.environ["PATH"] = tool_path + os.pathsep + os.environ.get("PATH", "")


ensure_environment()

if readline:
    readline.parse_and_bind("\\C-l: clear-screen")


def color(code: int, value: str) -> str:
    return f"\033[{code}m{value}\033[0m" if _TTY else value


def spinner(done: threading.Event, frames: str = "-\\|/") -> None:
    index = 0
    while not done.wait(0.1):
        print(f"\r  {color(90, frames[index % len(frames)] + ' thinking')}",
              end="", file=sys.stderr, flush=True)
        index += 1
    print("\r             \r", end="", file=sys.stderr, flush=True)


def find_files(roots: Iterable[Path], names: Iterable[str], limit: int = 40,
               excluded_roots: Iterable[Path] = ()) -> str:
    """Return a compact list of relevant files for the model's system context."""
    names = {name.lower() for name in names}
    excluded = {Path(root).expanduser().resolve() for root in excluded_roots}
    found: List[str] = []
    home = str(Path.home())
    for root in roots:
        root = Path(root).expanduser()
        if not root.is_dir():
            continue
        for base, dirs, files in os.walk(root):
            if Path(base).resolve() in excluded:
                dirs[:] = []
                continue
            dirs[:] = [directory for directory in dirs if directory not in SKIP_DIRS]
            for name in files:
                if name.lower() not in names:
                    continue
                path = str(Path(base, name).resolve())
                display = "~" + path[len(home):] if path.startswith(home + os.sep) else path
                found.append(display)
                if len(found) >= limit:
                    return ", ".join(sorted(dict.fromkeys(found)))
    return ", ".join(sorted(dict.fromkeys(found))) or "none"


@dataclass
class AgentConfig:
    model: str = DEFAULT_MODEL
    reasoning: str = DEFAULT_REASONING
    speed: str = DEFAULT_SPEED
    approval_mode: str = DEFAULT_APPROVAL
    max_steps: int = MAX_STEPS

    def __post_init__(self) -> None:
        self.model = self.model.strip() or DEFAULT_MODEL
        self.reasoning = normalize_reasoning(self.reasoning)
        self.approval_mode = normalize_approval(self.approval_mode)
        self.speed = self.speed.strip().lower() or DEFAULT_SPEED


@dataclass
class AgentResult:
    status: str
    answer: str = ""
    response_id: Optional[str] = None
    usage: Dict[str, int] = field(default_factory=dict)
    reasoning_summary: str = ""
    pending: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


def normalize_reasoning(value: str) -> str:
    for level in REASONING_LEVELS:
        if str(value).strip().lower() == level.lower():
            return level
    raise ValueError(f"reasoning must be one of: {', '.join(REASONING_LEVELS)}")


def normalize_approval(value: str) -> str:
    value = str(value).strip().lower()
    if value not in APPROVAL_MODES:
        raise ValueError(f"approval must be one of: {', '.join(APPROVAL_MODES)}")
    return value


def api_key() -> str:
    key = os.getenv("OPENAI_API_KEY") or os.getenv("OPEN_API_KEY")
    if not key:
        raise RuntimeError("set OPENAI_API_KEY (or OPEN_API_KEY)")
    return key


def system_message() -> str:
    return f"""You are Solith, a general-purpose agent with shell, planning, goal, and public web tools.
Use the tools to inspect, edit, install, test, search, automate, and answer.
Be concise, tenacious, and relentlessly useful. Keep taking shell steps until done or blocked.
Output short plain-text snippets optimized for terminal reading; no markdown rendering or syntax highlighting.
Never run destructive commands unless explicitly requested.
For multi-step work, create and maintain a visible plan. Echo plan updates as you proceed.
Create a goal only for explicit ongoing objectives or bounded iteration; continue active goals until they are complete, blocked, or bounded by the goal/framework limit.
Use web_search and web_fetch for current public information, and cite the source URLs you use.
project root: {ROOT_DIR}
cwd: {os.getcwd()}
platform: {platform.platform()}
python: {sys.version.split()[0]}
shell: {os.getenv('SHELL', '')}
Important docs (read as needed): {find_files([ROOT_DIR], {'claude.md', 'agent.md', 'agents.md', 'readme.md'})}
Built-in skills (read as needed): {find_files([BUILTIN_SKILLS_DIR], {'skill.md', 'skills.md'})}
Project skills (read as needed): {find_files([SKILLS_DIR], {'skill.md', 'skills.md'}, excluded_roots=[BUILTIN_SKILLS_DIR])}
Project tools directory: {TOOLS_DIR}
"""


TOOL = {
    "type": "function",
    "name": "execute_shell",
    "description": "Run a shell command with inherited environment.",
    "parameters": {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "description": {
                "type": "string",
                "description": "Why this command is useful right now, in 5-10 words.",
            },
            "cwd": {"type": ["string", "null"]},
            "timeout": {"type": "integer"},
            "env": {"type": "object", "additionalProperties": {"type": "string"}},
        },
        "required": ["command", "description"],
        "additionalProperties": False,
    },
}

BUILTIN_TOOLS = solith_builtins.TOOL_SCHEMAS


def request_body(payload: Any, config: AgentConfig, previous: Optional[str] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "model": API_MODEL_ALIASES.get(config.model, config.model),
        "instructions": system_message(),
        "tools": [TOOL, *BUILTIN_TOOLS],
        "input": payload,
        "stream": True,
        "reasoning": {"effort": REASONING_EFFORT[config.reasoning], "summary": "auto"},
    }
    if previous:
        body["previous_response_id"] = previous
    return body


def execute_shell(command: str, description: Optional[str] = None,
                  cwd: Optional[str] = None, timeout: int = 60,
                  env: Optional[Dict[str, str]] = None) -> str:
    """Run a shell command while preserving the project tools directory in PATH."""
    run_env = {**os.environ, **(env or {})}
    tool_path = str(TOOLS_DIR)
    path_entries = run_env.get("PATH", "").split(os.pathsep)
    if tool_path not in path_entries:
        run_env["PATH"] = tool_path + os.pathsep + run_env.get("PATH", "")
    try:
        process = subprocess.run(
            command,
            shell=True,
            cwd=os.path.abspath(cwd or os.getcwd()),
            env=run_env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        return f"$ {command}\nexit {process.returncode}\n{process.stdout}"[-12000:]
    except subprocess.TimeoutExpired as error:
        output = error.stdout or ""
        return f"$ {command}\ntimeout after {timeout}s\n{output}"[-12000:]
    except Exception as error:  # pragma: no cover - defensive boundary
        return f"{type(error).__name__}: {error}"


def tool_call_detail(name: str, args: Dict[str, Any]) -> str:
    if name == "execute_shell":
        return "$ " + str(args.get("command", ""))
    if name == "web_search":
        return "query: " + str(args.get("query", ""))
    if name == "web_fetch":
        return "url: " + str(args.get("url", ""))
    if name in BUILTIN_TOOL_NAMES:
        return name
    return str(args)


def terminal_approval(args: Dict[str, Any], config: AgentConfig,
                      name: str = "execute_shell") -> Optional[bool]:
    """Show a tool request and ask for approval when the mode requires it."""
    print(f"\n{color(90, '# ' + name)}", file=sys.stderr)
    print(f"{color(32, tool_call_detail(name, args))}", file=sys.stderr)
    for key in ("description", "cwd", "timeout", "env"):
        if args.get(key) not in (None, "", {}):
            print(f"{color(90, f'{key}: {args[key]}')}", file=sys.stderr)
    if config.approval_mode == "all":
        return True
    if config.approval_mode == "deny":
        return False
    try:
        choice = input(
            f"Approve? {color(32, '[y] Approve')}  "
            f"{color(33, '[a] Approve All')}  {color(31, '[n] Deny')}: "
        ).strip().lower()
    except EOFError:
        return False
    if choice in ("a", "all"):
        config.approval_mode = "all"
        return True
    return choice in ("y", "yes")


def iter_events(response: Any) -> Iterable[Dict[str, Any]]:
    """Yield JSON events from a Responses API server-sent event stream."""
    for raw_line in response:
        line = raw_line.decode("utf-8", "replace").strip()
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            yield json.loads(data)
        except json.JSONDecodeError:
            continue


def stream_response(payload: Any, previous: Optional[str], config: AgentConfig,
                    on_event: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """Stream one model response and return its completed response object."""
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}
    request = Request(API_URL, json.dumps(request_body(payload, config, previous)).encode(), headers=headers)
    response_object: Dict[str, Any] = {}
    output_items: List[Dict[str, Any]] = []
    text_parts: List[str] = []
    reasoning_parts: List[str] = []
    done = threading.Event() if _TTY and on_event is None else None
    thread = threading.Thread(target=spinner, args=(done,), daemon=True) if done else None
    if thread:
        thread.start()
    try:
        with urlopen(request, timeout=API_TIMEOUT) as response:
            for event in iter_events(response):
                event_type = event.get("type", "")
                if event_type == "response.output_text.delta":
                    delta = event.get("delta", "")
                    text_parts.append(delta)
                    if on_event:
                        on_event({"type": "text_delta", "text": delta})
                elif event_type in ("response.reasoning_summary_text.delta", "response.reasoning_summary.delta"):
                    delta = event.get("delta", "")
                    reasoning_parts.append(delta)
                    if on_event:
                        on_event({"type": "reasoning_delta", "text": delta})
                elif event_type == "response.output_item.done":
                    item = event.get("item")
                    if isinstance(item, dict):
                        output_items.append(item)
                elif event_type == "response.completed":
                    response_object = event.get("response", {})
                    if isinstance(response_object, dict):
                        output_items = response_object.get("output", output_items)
                        response_id = response_object.get("id")
                        if response_id and on_event:
                            on_event({"type": "response_id", "response_id": response_id})
        if not response_object:
            response_object = {"id": None, "output": output_items}
        if output_items and "output" not in response_object:
            response_object["output"] = output_items
        if text_parts and not response_object.get("output_text"):
            response_object["output_text"] = "".join(text_parts)
        if reasoning_parts:
            response_object["reasoning_summary"] = "".join(reasoning_parts)
        usage = response_object.get("usage") or {}
        if on_event:
            on_event({"type": "usage", "usage": usage})
        return response_object
    except HTTPError as error:
        details = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"OpenAI API error {error.code}: {details[:1000]}") from error
    finally:
        if done:
            done.set()
        if thread:
            thread.join()


def response_text(response: Dict[str, Any]) -> str:
    if response.get("output_text"):
        return str(response["output_text"])
    return "".join(
        part.get("text", "")
        for item in response.get("output", [])
        if isinstance(item, dict) and item.get("type") == "message"
        for part in item.get("content", [])
        if isinstance(part, dict) and part.get("type") == "output_text"
    )


def reasoning_summary(response: Dict[str, Any]) -> str:
    if response.get("reasoning_summary"):
        return str(response["reasoning_summary"])
    parts: List[str] = []
    for item in response.get("output", []):
        if not isinstance(item, dict) or item.get("type") != "reasoning":
            continue
        for summary in item.get("summary", []):
            if isinstance(summary, dict):
                parts.append(summary.get("text", ""))
    return "".join(parts)


def function_calls(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [item for item in response.get("output", [])
            if isinstance(item, dict) and item.get("type") == "function_call"]


def tool_call_event(call: Dict[str, Any]) -> Dict[str, Any]:
    args, _ = parse_tool_arguments(call)
    return {"type": "tool_call", "name": call.get("name", "unknown"),
            "call_id": call.get("call_id"), "arguments": args}


def parse_tool_arguments(call: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """Decode a model function call and require an object as its arguments."""
    try:
        value = json.loads(call.get("arguments") or "{}")
    except (TypeError, json.JSONDecodeError) as error:
        return {}, f"bad arguments: {error}"
    if not isinstance(value, dict):
        return {}, "bad arguments: expected a JSON object"
    return value, None


def tool_output(call: Dict[str, Any], approved: bool, state_key: Optional[str] = None,
                on_event: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    name = call.get("name") or "execute_shell"
    args, error = parse_tool_arguments(call)
    if error:
        result = error
    elif name in BUILTIN_TOOL_NAMES:
        if not approved and name in APPROVAL_TOOL_NAMES:
            result = "denied by user"
        else:
            try:
                builtin = solith_builtins.execute(name, args, state_key)
                result = builtin.output
                if on_event:
                    for event in builtin.events:
                        on_event(event)
            except Exception as error:
                result = f"{type(error).__name__}: {error}"
    elif name not in KNOWN_TOOL_NAMES:
        result = f"unknown tool: {name}"
    elif not 5 <= len(args.get("description", "").split()) <= 10:
        result = "bad arguments: description must be 5-10 words"
    elif not approved:
        result = "denied by user"
    else:
        try:
            result = execute_shell(**args)
        except (TypeError, ValueError) as error:
            result = f"bad arguments: {error}"
    return {"type": "function_call_output", "call_id": call["call_id"], "output": result}


def add_usage(total: Dict[str, int], usage: Dict[str, Any]) -> Dict[str, int]:
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            total[key] = total.get(key, 0) + value
    return total


def collect_tool_outputs(calls: List[Dict[str, Any]], config: AgentConfig,
                         approve: Optional[Callable[[Dict[str, Any]], Optional[bool]]],
                         decisions: Optional[List[Optional[bool]]] = None,
                         state_key: Optional[str] = None,
                         on_event: Optional[Callable[[Dict[str, Any]], None]] = None
                         ) -> Tuple[Optional[List[Dict[str, Any]]], List[Optional[bool]], Optional[int]]:
    """Resolve a complete function-call batch before sending any outputs."""
    decisions = list(decisions or [None] * len(calls))
    if len(decisions) != len(calls):
        decisions = (decisions + [None] * len(calls))[:len(calls)]
    for index, call in enumerate(calls):
        if decisions[index] is not None:
            continue
        name = call.get("name") or "execute_shell"
        args, error = parse_tool_arguments(call)
        if error or (name not in APPROVAL_TOOL_NAMES and name != "execute_shell"):
            decisions[index] = True
            continue
        decision_args = {**args, "_tool_name": name}
        decision = (approve(decision_args) if approve
                    else terminal_approval(args, config, name))
        if decision is None:
            return None, decisions, index
        decisions[index] = bool(decision)
    return [tool_output(call, bool(decisions[index]), state_key, on_event)
            for index, call in enumerate(calls)], decisions, None


def run_agent(prompt: Any, previous: Optional[str] = None, config: Optional[AgentConfig] = None,
              on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
              approve: Optional[Callable[[Dict[str, Any]], Optional[bool]]] = None,
              resume: Optional[Dict[str, Any]] = None,
              state_key: Optional[str] = None) -> AgentResult:
    """Run a turn, pausing with a resumable request when approval is needed."""
    config = config or AgentConfig()
    usage: Dict[str, int] = dict(resume.get("usage", {})) if resume else {}
    summaries: List[str] = list(resume.get("summaries", [])) if resume else []
    steps = int(resume.get("steps", 0)) if resume else 0
    goal_iterations = int(resume.get("goal_iterations", 0)) if resume else 0
    response_calls_already_announced = bool(resume)
    try:
        if resume:
            calls = resume.get("calls") or [resume["call"]]
            decisions = list(resume.get("decisions", [None] * len(calls)))
            next_index = int(resume.get("next_index", 0))
            decisions[next_index] = bool(resume["approved"])
            outputs, decisions, waiting = collect_tool_outputs(
                calls, config, approve, decisions, state_key, on_event)
            if waiting is not None:
                return AgentResult(
                    "approval_required", response_id=resume["response_id"], usage=usage,
                    reasoning_summary="\n".join(summaries),
                    pending={"calls": calls, "decisions": decisions, "next_index": waiting,
                             "response_id": resume["response_id"], "usage": usage,
                             "summaries": summaries, "steps": steps,
                             "goal_iterations": goal_iterations},
                )
            response = stream_response(outputs, resume["response_id"], config, on_event)
            response_calls_already_announced = False
        else:
            response = stream_response(prompt, previous, config, on_event)
        while steps < config.max_steps:
            steps += 1
            add_usage(usage, response.get("usage") or {})
            summary = reasoning_summary(response)
            if summary:
                summaries.append(summary)
            calls = function_calls(response)
            if calls and on_event and not response_calls_already_announced:
                for call in calls:
                    on_event(tool_call_event(call))
            response_calls_already_announced = False
            if not calls:
                goal = solith_builtins.current_goal(state_key)
                if goal and goal.get("status") == "active":
                    limit = min(config.max_steps, int(goal.get("max_steps", MAX_GOAL_ITERATIONS)))
                    if goal_iterations < limit:
                        goal_iterations += 1
                        if on_event:
                            on_event({"type": "goal_iteration", "iteration": goal_iterations,
                                      "limit": limit})
                        response = stream_response(
                            "Continue working toward the active goal. Take the next necessary action; "
                            "do not stop merely to report progress. Use tools or mark the goal complete "
                            "or blocked when appropriate.", response.get("id"), config, on_event)
                        continue
                    return AgentResult("stopped", "stopped: goal iteration limit reached", response.get("id"),
                                       usage, "\n".join(summaries))
                return AgentResult("complete", response_text(response), response.get("id"), usage,
                                   "\n".join(summaries))
            outputs, decisions, waiting = collect_tool_outputs(
                calls, config, approve, state_key=state_key, on_event=on_event)
            if waiting is not None:
                return AgentResult(
                    "approval_required", response_id=response.get("id"), usage=usage,
                    reasoning_summary="\n".join(summaries),
                    pending={"calls": calls, "decisions": decisions, "next_index": waiting,
                             "response_id": response.get("id"), "usage": usage,
                             "summaries": summaries, "steps": steps,
                             "goal_iterations": goal_iterations},
                )
            response = stream_response(outputs, response.get("id"), config, on_event)
        return AgentResult("stopped", "stopped: too many tool calls", response.get("id"), usage,
                           "\n".join(summaries))
    except Exception as error:
        return AgentResult("error", error=str(error), usage=usage,
                           reasoning_summary="\n".join(summaries))


def run(prompt: Any, previous: Optional[str] = None, config: Optional[AgentConfig] = None):
    """Compatibility wrapper returning the original (answer, response_id) pair."""
    result = run_agent(prompt, previous, config)
    if result.status != "complete":
        return result.error or result.answer or result.status, result.response_id
    return result.answer, result.response_id


def load_sessions() -> List[Dict[str, Any]]:
    try:
        with SESSIONS_FILE.open(encoding="utf-8") as handle:
            value = json.load(handle)
            return value if isinstance(value, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_session(response_id: Optional[str], label: str, config: Optional[AgentConfig] = None,
                 state_key: Optional[str] = None) -> None:
    sessions = load_sessions()
    config = config or AgentConfig()
    sessions = [session for session in sessions
                if not (session.get("label") == label and session.get("cwd") == os.getcwd())]
    sessions.append({"id": response_id, "label": label[:80], "cwd": os.getcwd(),
                     "ts": int(time.time()), "model": config.model,
                     "reasoning": config.reasoning, "speed": config.speed,
                     "state_key": state_key or label})
    SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with SESSIONS_FILE.open("w", encoding="utf-8") as handle:
        json.dump(sessions[-50:], handle, indent=2)


def pick_session() -> Dict[str, Any]:
    sessions = [session for session in load_sessions() if session.get("cwd") == os.getcwd()][-10:]
    if not sessions:
        raise SystemExit("no sessions in this directory")
    for index, session in enumerate(reversed(sessions)):
        age = int(time.time()) - session.get("ts", int(time.time()))
        label = f"{age // 60}m" if age < 3600 else f"{age // 3600}h" if age < 86400 else f"{age // 86400}d"
        print(f"  {color(90, str(index))}  {session.get('label', 'untitled')}  {color(90, label + ' ago')}")
    try:
        choice = input(f"{color(1, 'solith')}{color(90, '#')} ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit(0)
    try:
        return sessions[-(int(choice) + 1)]
    except (ValueError, IndexError) as error:
        raise SystemExit("invalid session") from error


def cli_event(event: Dict[str, Any]) -> None:
    if event["type"] == "tool_call":
        print(f"\n{color(90, '[tool] ' + event.get('name', 'unknown'))}", file=sys.stderr)
        print(color(32, tool_call_detail(event.get("name", "unknown"), event.get("arguments", {}))),
              file=sys.stderr)
    elif event["type"] == "text_delta":
        print(event["text"], end="", flush=True)
    elif event["type"] == "reasoning_delta":
        print(f"\n{color(90, '[reasoning] ' + event['text'])}", end="", file=sys.stderr, flush=True)
    elif event["type"] == "plan_update":
        print("\nplan:", file=sys.stderr)
        for step in event.get("plan", []):
            marker = "x" if step.get("status") == "completed" else ">" if step.get("status") == "in_progress" else " "
            print(f"  [{marker}] {step.get('step', '')}", file=sys.stderr)
    elif event["type"] == "goal_update":
        goal = event.get("goal") or {}
        if goal:
            print(f"\ngoal [{goal.get('status', 'unknown')}]: {goal.get('objective', '')}", file=sys.stderr)
    elif event["type"] == "goal_iteration":
        print(f"\ngoal iteration {event.get('iteration')} of {event.get('limit')}", file=sys.stderr)
    elif event["type"] == "web_sources":
        sources = event.get("sources") or []
        if sources:
            print("\nsources:", file=sys.stderr)
            for source in sources:
                print(f"  - {source.get('title', source.get('url', ''))}: {source.get('url', '')}", file=sys.stderr)


def repl(previous: Optional[str], label: Optional[str], config: AgentConfig,
         state_key: Optional[str] = None) -> None:
    state_key = state_key or uuid.uuid4().hex
    print(color(1, "solith") + " repl " + color(90, "(:q quit, :reset reset)"))
    while True:
        try:
            prompt = input(color(36, "solith > ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not prompt:
            continue
        if prompt.lower() in (":q", "quit", "exit"):
            return
        if prompt.lower() in (":reset", "reset"):
            previous, label = None, None
            print(color(90, "reset"))
            continue
        result = run_agent(prompt, previous, config, cli_event, state_key=state_key)
        if result.status != "complete":
            print(result.error or result.answer or result.status, file=sys.stderr)
            continue
        previous = result.response_id
        label = label or prompt
        save_session(previous, label, config, state_key)
        print(f"\n{color(90, 'tokens: ' + str(result.usage.get('total_tokens', 0)))}")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-c", "--continue", dest="continue_session", action="store_true",
                        help="continue the most recent session")
    parser.add_argument("-s", "--session", action="store_true", help="pick a saved session")
    parser.add_argument("--model", default=os.getenv("SOLITH_MODEL", DEFAULT_MODEL))
    parser.add_argument("--reasoning", default=os.getenv("SOLITH_REASONING", DEFAULT_REASONING),
                        choices=REASONING_LEVELS, type=lambda value: value.title())
    parser.add_argument("--speed", default=os.getenv("SOLITH_SPEED", DEFAULT_SPEED))
    parser.add_argument("--approval", default=os.getenv("SOLITH_APPROVAL", DEFAULT_APPROVAL),
                        choices=APPROVAL_MODES)
    parser.add_argument("prompt", nargs="*")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = parse_args(argv)
    config = AgentConfig(args.model, args.reasoning, args.speed, args.approval)
    previous = label = state_key = None
    if args.session or args.continue_session:
        session = pick_session() if args.session else next(
            (item for item in reversed(load_sessions()) if item.get("cwd") == os.getcwd()), None)
        if not session:
            raise SystemExit("no sessions in this directory")
        previous, label = session.get("id"), session.get("label")
        state_key = session.get("state_key") or label
        print(color(90, f"resuming: {label}"))
    prompt = " ".join(args.prompt)
    if prompt:
        state_key = state_key or uuid.uuid4().hex
        result = run_agent(prompt, previous, config, cli_event, state_key=state_key)
        if result.status != "complete":
            raise SystemExit(result.error or result.answer or result.status)
        save_session(result.response_id, label or prompt, config, state_key)
        print(f"\n{color(90, 'tokens: ' + str(result.usage.get('total_tokens', 0)))}")
    else:
        repl(previous, label, config, state_key)


if __name__ == "__main__":
    main()
