"""Built-in planning, goal, search, and web-fetch tools for Solith."""

import ipaddress
import json
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT_DIR = Path(__file__).resolve().parent
STATE_FILE = Path(os.getenv("SOLITH_STATE_FILE", str(ROOT_DIR / ".solith_builtin_state.json")))
MAX_BYTES = 2_000_000
MAX_OUTPUT = 12_000
WEB_TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36 Solith/1.0"
STATE_LOCK = threading.Lock()


@dataclass
class BuiltinResult:
    output: str
    events: List[Dict[str, Any]] = field(default_factory=list)


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _trim(value: str, limit: int = MAX_OUTPUT) -> str:
    value = value.strip()
    return value if len(value) <= limit else value[:limit] + "\n[output truncated]"


def _read_store() -> Dict[str, Any]:
    try:
        with STATE_FILE.open(encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _write_store(store: Dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_suffix(STATE_FILE.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(store, handle, indent=2, ensure_ascii=False)
    os.replace(temporary, STATE_FILE)


def _state_key(value: Optional[str]) -> str:
    return str(value or os.getcwd())


def _get_state(key: Optional[str], store: Dict[str, Any]) -> Dict[str, Any]:
    state_key = _state_key(key)
    state = store.get(state_key)
    if not isinstance(state, dict):
        state = {}
        store[state_key] = state
    return state


def _save_state(key: Optional[str], update: Dict[str, Any]) -> None:
    with STATE_LOCK:
        store = _read_store()
        state = _get_state(key, store)
        state.update(update)
        state["updated"] = int(time.time())
        _write_store(store)


def _normalize_steps(steps: Any) -> List[Dict[str, str]]:
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list")
    if len(steps) > 100:
        raise ValueError("a plan may contain at most 100 steps")
    normalized: List[Dict[str, str]] = []
    for item in steps:
        if isinstance(item, str):
            text, status = item.strip(), "pending"
        elif isinstance(item, dict):
            text = str(item.get("step", "")).strip()
            status = str(item.get("status", "pending")).strip().lower()
        else:
            raise ValueError("each plan step must be text or an object")
        if not text:
            raise ValueError("plan steps cannot be empty")
        if status not in {"pending", "in_progress", "completed"}:
            raise ValueError("plan step status must be pending, in_progress, or completed")
        normalized.append({"step": text, "status": status})
    if sum(item["status"] == "in_progress" for item in normalized) > 1:
        raise ValueError("only one plan step may be in_progress")
    return normalized


def _plan_result(key: Optional[str], steps: Any, explanation: str = "") -> BuiltinResult:
    plan = _normalize_steps(steps)
    _save_state(key, {"plan": plan})
    return BuiltinResult(
        _compact({"status": "updated", "plan": plan, "explanation": explanation}),
        [{"type": "plan_update", "plan": plan, "explanation": explanation}],
    )


def _goal_result(key: Optional[str], objective: str, token_budget: Any = None,
                 max_steps: Any = None) -> BuiltinResult:
    objective = str(objective or "").strip()
    if not objective:
        raise ValueError("objective is required")
    goal: Dict[str, Any] = {"objective": objective, "status": "active", "created": int(time.time())}
    if token_budget is not None:
        goal["token_budget"] = max(1, int(token_budget))
    if max_steps is not None:
        goal["max_steps"] = max(1, int(max_steps))
    _save_state(key, {"goal": goal})
    return BuiltinResult(_compact({"status": "created", "goal": goal}),
                         [{"type": "goal_update", "goal": goal}])


def _get_goal(key: Optional[str]) -> BuiltinResult:
    goal = current_goal(key)
    return BuiltinResult(_compact({"goal": goal if isinstance(goal, dict) else None}),
                         [{"type": "goal_update", "goal": goal}])


def current_goal(key: Optional[str]) -> Optional[Dict[str, Any]]:
    with STATE_LOCK:
        state = _get_state(key, _read_store())
        goal = state.get("goal")
    return dict(goal) if isinstance(goal, dict) else None


def _update_goal(key: Optional[str], status: str, explanation: str = "") -> BuiltinResult:
    status = str(status or "").strip().lower()
    if status not in {"active", "complete", "blocked"}:
        raise ValueError("goal status must be active, complete, or blocked")
    with STATE_LOCK:
        store = _read_store()
        state = _get_state(key, store)
        goal = state.get("goal")
        if not isinstance(goal, dict):
            raise ValueError("no active goal exists")
        goal = dict(goal, status=status, updated=int(time.time()))
        if explanation:
            goal["explanation"] = explanation
        state["goal"] = goal
        state["updated"] = int(time.time())
        _write_store(store)
    return BuiltinResult(_compact({"status": "updated", "goal": goal}),
                         [{"type": "goal_update", "goal": goal}])


class DocumentParser(HTMLParser):
    """Extract readable document text without executing page content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.lines: List[str] = []
        self.links: List[Dict[str, str]] = []
        self._skip = 0
        self._title = False
        self._link: Optional[Dict[str, str]] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        attributes = dict(attrs)
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        elif tag == "title" and not self._skip:
            self._title = True
        elif tag == "a" and not self._skip and attributes.get("href"):
            self._link = {"url": attributes["href"] or "", "text": ""}

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"} and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._title = False
        elif tag == "a" and self._link:
            if self._link["text"].strip():
                self.links.append({key: value.strip() for key, value in self._link.items()})
            self._link = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = " ".join(data.split())
        if not text:
            return
        if self._title:
            self.title += (" " if self.title else "") + text
        if self._link is not None:
            self._link["text"] += (" " if self._link["text"] else "") + text
        self.lines.append(text)


class DuckDuckGoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[Dict[str, str]] = []
        self._current: Optional[Dict[str, str]] = None
        self._mode: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "a" and "result__a" in classes:
            self._current = {"title": "", "url": "", "snippet": ""}
            self._current["url"] = _unwrap_search_url(attributes.get("href") or "")
            self._mode = "title"
        elif self._current and tag in {"a", "div", "span"} and "result__snippet" in classes:
            self._mode = "snippet"

    def handle_endtag(self, tag: str) -> None:
        if self._current and tag == "a" and self._mode == "title":
            self._mode = None
        elif self._current and self._mode == "snippet" and tag in {"div", "span"}:
            self._mode = None
            if self._current["title"] or self._current["snippet"]:
                self.results.append(self._current)
                self._current = None

    def handle_data(self, data: str) -> None:
        if not self._current or not self._mode:
            return
        text = " ".join(data.split())
        if text:
            self._current[self._mode] += (" " if self._current[self._mode] else "") + text


def _unwrap_search_url(value: str) -> str:
    if value.startswith("//"):
        value = "https:" + value
    parsed = urlparse(value)
    if parsed.path.endswith("/l/") or parsed.path == "/l/":
        return unquote(parse_qs(parsed.query).get("uddg", [value])[0])
    return value


def _safe_url(url: str) -> str:
    parsed = urlparse(str(url).strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("url must use http or https")
    host = parsed.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        raise ValueError("local hosts are not allowed")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port, type=socket.SOCK_STREAM)}
    except socket.gaierror as error:
        raise ValueError(f"could not resolve host: {host}") from error
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError("private or local network addresses are not allowed")
    return parsed.geturl()


class SafeRedirectHandler(HTTPRedirectHandler):
    """Reject redirects to private or local network addresses."""

    def redirect_request(self, request: Request, response: Any, code: int,
                         message: str, headers: Any, new_url: str) -> Optional[Request]:
        target = urljoin(request.full_url, new_url)
        _safe_url(target)
        return super().redirect_request(request, response, code, message, headers, target)


URL_OPENER = build_opener(SafeRedirectHandler)


def _fetch_urllib(url: str) -> Tuple[bytes, str, str]:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.1"})
    with URL_OPENER.open(request, timeout=WEB_TIMEOUT) as response:
        final_url = _safe_url(response.geturl())
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise RuntimeError(f"response exceeds {MAX_BYTES} bytes")
        content_type = response.headers.get_content_type()
        charset = response.headers.get_content_charset() or "utf-8"
        return data, content_type, charset


def _fetch_playwright(url: str) -> Tuple[bytes, str, str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise RuntimeError("request was blocked and optional Playwright is not installed") from error
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(user_agent=USER_AGENT)
                page.goto(url, wait_until="domcontentloaded", timeout=WEB_TIMEOUT * 1000)
                _safe_url(page.url)
                content = page.content().encode("utf-8")
            finally:
                browser.close()
            if len(content) > MAX_BYTES:
                raise RuntimeError(f"response exceeds {MAX_BYTES} bytes")
            return content, "text/html", "utf-8"
    except Exception as error:
        raise RuntimeError(f"Playwright fetch failed: {error}") from error


def _fetch(url: str) -> Tuple[bytes, str, str]:
    safe = _safe_url(url)
    try:
        return _fetch_urllib(safe)
    except (HTTPError, URLError, TimeoutError, RuntimeError) as error:
        if isinstance(error, RuntimeError) and "exceeds" in str(error):
            raise
        return _fetch_playwright(safe)


def _decode(data: bytes, charset: str) -> str:
    try:
        return data.decode(charset, "replace")
    except (LookupError, UnicodeError):
        return data.decode("utf-8", "replace")


def web_fetch(url: str) -> BuiltinResult:
    data, content_type, charset = _fetch(url)
    text = _decode(data, charset)
    if content_type in {"text/html", "application/xhtml+xml"} or "<html" in text[:1000].lower():
        parser = DocumentParser()
        parser.feed(text)
        body = "\n".join(dict.fromkeys(parser.lines))
        output = {"url": url, "title": parser.title, "text": _trim(body), "links": parser.links[:30]}
        sources = [{"title": parser.title or url, "url": url}]
    else:
        output = {"url": url, "content_type": content_type, "text": _trim(text)}
        sources = [{"title": url, "url": url}]
    return BuiltinResult(_compact(output), [{"type": "web_sources", "sources": sources}])


def web_search(query: str, domains: Optional[List[str]] = None, max_results: int = 5) -> BuiltinResult:
    query = str(query or "").strip()
    if not query:
        raise ValueError("query is required")
    max_results = max(1, min(int(max_results), 10))
    terms = [query] + [f"site:{domain}" for domain in (domains or []) if str(domain).strip()]
    url = "https://html.duckduckgo.com/html/?q=" + quote_plus(" ".join(terms))
    data, _, charset = _fetch(url)
    parser = DuckDuckGoParser()
    parser.feed(_decode(data, charset))
    results = parser.results[:max_results]
    if not results:
        raise RuntimeError("search returned no parseable results")
    output = {"query": query, "results": results}
    sources = [{"title": item["title"], "url": item["url"]} for item in results if item.get("url")]
    return BuiltinResult(_compact(output), [{"type": "web_sources", "sources": sources}])


PLAN_STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "step": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["pending", "in_progress", "completed"],
        },
    },
    "required": ["step"],
    "additionalProperties": False,
}

TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "name": "create_plan",
        "description": "Create a visible multi-step plan for the current task.",
        "parameters": {
            "type": "object",
            "properties": {
                "steps": {"type": "array", "items": PLAN_STEP_SCHEMA},
                "explanation": {"type": "string"},
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "update_plan",
        "description": "Update the visible plan as work progresses.",
        "parameters": {
            "type": "object",
            "properties": {
                "steps": {"type": "array", "items": PLAN_STEP_SCHEMA},
                "explanation": {"type": "string"},
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "create_goal",
        "description": "Create an explicit bounded objective for continuing work.",
        "parameters": {
            "type": "object",
            "properties": {
                "objective": {"type": "string"},
                "token_budget": {"type": "integer", "minimum": 1},
                "max_steps": {"type": "integer", "minimum": 1},
            },
            "required": ["objective"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "get_goal",
        "description": "Read the current explicit goal and its status.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "update_goal",
        "description": "Mark the current goal active, complete, or blocked.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["active", "complete", "blocked"],
                },
                "explanation": {"type": "string"},
            },
            "required": ["status"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "web_search",
        "description": "Search the public web and return source-linked results.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "domains": {"type": "array", "items": {"type": "string"}},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "web_fetch",
        "description": "Fetch a public URL and extract readable content and links.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
]


def execute(name: str, args: Dict[str, Any], state_key: Optional[str] = None) -> BuiltinResult:
    if name == "create_plan":
        return _plan_result(state_key, args.get("steps"), str(args.get("explanation", "")))
    if name == "update_plan":
        return _plan_result(state_key, args.get("steps"), str(args.get("explanation", "")))
    if name == "create_goal":
        return _goal_result(state_key, args.get("objective", ""), args.get("token_budget"), args.get("max_steps"))
    if name == "get_goal":
        return _get_goal(state_key)
    if name == "update_goal":
        return _update_goal(state_key, args.get("status", ""), str(args.get("explanation", "")))
    if name == "web_search":
        return web_search(args.get("query", ""), args.get("domains"), args.get("max_results", 5))
    if name == "web_fetch":
        return web_fetch(args.get("url", ""))
    raise ValueError(f"unknown built-in tool: {name}")
