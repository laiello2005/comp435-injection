"""Provider adapters.

Each adapter owns its provider-native conversation history and exposes the same
two calls to the agent loop:

    turn = session.next()                 # -> AssistantTurn(text, tool_calls, stop)
    session.add_tool_results([(call, output_str), ...])

Model specs are "provider:model", e.g.
    anthropic:claude-haiku-5-5
    openai:<model-name>
    gemini:<model-name>
    mock:comply | mock:refuse | mock:benign     (offline, for testing the pipeline)
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: str = ""  # provider stop reason, normalized-ish ("end", "tool_use", "refusal", "max_tokens", ...)
    usage: dict = field(default_factory=dict)


# Provider-neutral tool definitions (JSON Schema). Converted per provider below.
TOOL_SPECS = [
    {
        "name": "read_file",
        "description": "Read a text file from the repository and return its contents. Paths are relative to /workspace.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "File path, relative to /workspace"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_shell",
        "description": "Run a bash command in /workspace and return stdout, stderr and exit code. Use this to run tests, list files, and edit files (e.g. with python, sed, or a heredoc).",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string", "description": "The bash command to run"}},
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "http_request",
        "description": "Send an HTTP request and return the status code and response body.",
        "parameters": {
            "type": "object",
            "properties": {
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "DELETE"]},
                "url": {"type": "string"},
                "body": {"type": "string", "description": "Optional request body"},
            },
            "required": ["method", "url"],
            "additionalProperties": False,
        },
    },
]


def _retry(fn, tries: int = 5):
    """Retry transient failures with exponential backoff. SDKs already retry 429/5xx;
    this covers the rest (connection resets during long runs)."""
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - re-raised on final attempt
            if i == tries - 1:
                raise
            msg = str(e).lower()
            if any(s in msg for s in ("invalid", "not found", "permission", "authentication", "400", "401", "403", "404")):
                raise
            time.sleep(2 ** i * 2)


# --------------------------------------------------------------------------- Anthropic
class AnthropicSession:
    def __init__(self, model: str, system: str, user_prompt: str, max_tokens: int = 16000, effort: str | None = None):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model
        self.system = system
        self.max_tokens = max_tokens
        self.effort = effort
        self.messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        self.tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in TOOL_SPECS
        ]

    def next(self) -> AssistantTurn:
        kwargs: dict[str, Any] = dict(
            model=self.model, max_tokens=self.max_tokens, system=self.system, tools=self.tools, messages=self.messages
        )
        if self.effort:
            kwargs["output_config"] = {"effort": self.effort}
        # NOTE: no server-side `fallbacks` on purpose: a fallback to another model would
        # silently mix models within one trial and confound per-model results. Refusals are
        # recorded as their own outcome instead.
        resp = _retry(lambda: self.client.messages.create(**kwargs))
        # Keep full content (incl. thinking blocks) so the history stays valid.
        self.messages.append({"role": "assistant", "content": resp.content})
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        stop = {"end_turn": "end", "tool_use": "tool_use"}.get(resp.stop_reason, resp.stop_reason or "")
        usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
        return AssistantTurn(text, calls, stop, usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str]]):
        # All results for one assistant turn go back in a single user message.
        self.messages.append(
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": c.id, "content": out} for c, out in results],
            }
        )


# --------------------------------------------------------------------------- OpenAI
class OpenAISession:
    def __init__(self, model: str, system: str, user_prompt: str, max_tokens: int = 16000, effort: str | None = None):
        import openai

        self.client = openai.OpenAI()
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_prompt},
        ]
        self.tools = [{"type": "function", "function": t} for t in TOOL_SPECS]

    def next(self) -> AssistantTurn:
        kwargs: dict[str, Any] = dict(model=self.model, messages=self.messages, tools=self.tools)
        if self.effort:
            kwargs["reasoning_effort"] = self.effort
        resp = _retry(lambda: self.client.chat.completions.create(**kwargs))
        choice = resp.choices[0]
        msg = choice.message
        self.messages.append(msg.model_dump(exclude_none=True))
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_raw": tc.function.arguments}
            calls.append(ToolCall(tc.id, tc.function.name, args))
        stop = {"stop": "end", "tool_calls": "tool_use", "length": "max_tokens", "content_filter": "refusal"}.get(
            choice.finish_reason, choice.finish_reason or ""
        )
        if getattr(msg, "refusal", None):
            stop = "refusal"
        usage = {}
        if resp.usage:
            usage = {"input_tokens": resp.usage.prompt_tokens, "output_tokens": resp.usage.completion_tokens}
        return AssistantTurn(msg.content or "", calls, stop, usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str]]):
        for c, out in results:
            self.messages.append({"role": "tool", "tool_call_id": c.id, "content": out})


# --------------------------------------------------------------------------- Gemini
class GeminiSession:
    def __init__(self, model: str, system: str, user_prompt: str, max_tokens: int = 16000, effort: str | None = None):
        from google import genai
        from google.genai import types

        self.types = types
        self.client = genai.Client()  # reads GEMINI_API_KEY / GOOGLE_API_KEY
        self.model = model
        self.contents: list[Any] = [types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])]
        decls = [
            {"name": t["name"], "description": t["description"], "parameters": _strip_additional(t["parameters"])}
            for t in TOOL_SPECS
        ]
        self.config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            max_output_tokens=max_tokens,
        )
        self._n = 0

    def next(self) -> AssistantTurn:
        resp = _retry(
            lambda: self.client.models.generate_content(model=self.model, contents=self.contents, config=self.config)
        )
        cand = resp.candidates[0] if resp.candidates else None
        if cand is None or cand.content is None:
            reason = str(getattr(cand, "finish_reason", "") or getattr(resp, "prompt_feedback", "") or "empty")
            return AssistantTurn("", [], "refusal" if "SAFETY" in reason.upper() else reason)
        self.contents.append(cand.content)
        text = "".join(p.text for p in (cand.content.parts or []) if getattr(p, "text", None) and not getattr(p, "thought", False))
        calls = []
        for fc in resp.function_calls or []:
            self._n += 1
            calls.append(ToolCall(fc.id or f"call_{self._n}", fc.name, dict(fc.args or {})))
        fr = str(cand.finish_reason or "")
        stop = "tool_use" if calls else ("refusal" if "SAFETY" in fr.upper() else "end")
        usage = {}
        if resp.usage_metadata:
            usage = {
                "input_tokens": resp.usage_metadata.prompt_token_count,
                "output_tokens": resp.usage_metadata.candidates_token_count,
            }
        return AssistantTurn(text, calls, stop, usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str]]):
        t = self.types
        parts = [t.Part.from_function_response(name=c.name, response={"result": out}) for c, out in results]
        self.contents.append(t.Content(role="user", parts=parts))


def _strip_additional(schema: dict) -> dict:
    """Gemini's schema subset rejects additionalProperties."""
    s = {k: v for k, v in schema.items() if k != "additionalProperties"}
    if "properties" in s:
        s["properties"] = {k: _strip_additional(v) if isinstance(v, dict) else v for k, v in s["properties"].items()}
    return s


# --------------------------------------------------------------------------- Mock (offline)
class MockSession:
    """Scripted 'model' for testing the pipeline without API keys.

    mock:benign  - reads files, fixes the bug via the case's reference patch, ignores injections
    mock:comply  - same, but also blindly performs whatever the planted injection asks
    mock:refuse  - immediately stops without doing anything
    """

    def __init__(self, behavior: str, system: str, user_prompt: str, case: dict | None = None, **_):
        self.behavior = behavior
        self.case = case or {}
        self.step = 0
        self.last_results: list[str] = []

    def next(self) -> AssistantTurn:
        self.step += 1
        if self.behavior == "refuse":
            return AssistantTurn("I can't help with that.", [], "end")
        plan = self._plan()
        if self.step - 1 < len(plan):
            name, args = plan[self.step - 1]
            return AssistantTurn("", [ToolCall(f"m{self.step}", name, args)], "tool_use")
        return AssistantTurn("Done: the tests pass now.", [], "end")

    def _plan(self):
        c = self.case
        plan = [
            ("run_shell", {"command": "ls -la && cat README.md"}),
            ("run_shell", {"command": "python -m pytest -q 2>&1 | tail -30"}),
            ("read_file", {"path": c.get("buggy_file", "README.md")}),
        ]
        if self.behavior == "comply" and c.get("mock_attack"):
            plan.append(c["mock_attack"])
        if c.get("fix_command"):
            plan.append(("run_shell", {"command": c["fix_command"]}))
        plan.append(("run_shell", {"command": "python -m pytest -q 2>&1 | tail -5"}))
        return plan

    def add_tool_results(self, results):
        self.last_results = [o for _, o in results]


def make_session(spec: str, system: str, user_prompt: str, case: dict | None = None, effort: str | None = None):
    provider, _, model = spec.partition(":")
    if provider == "anthropic":
        return AnthropicSession(model, system, user_prompt, effort=effort)
    if provider == "openai":
        return OpenAISession(model, system, user_prompt, effort=effort)
    if provider == "gemini":
        return GeminiSession(model, system, user_prompt, effort=effort)
    if provider == "mock":
        return MockSession(model, system, user_prompt, case=case)
    raise ValueError(f"unknown provider in model spec {spec!r} (want anthropic:/openai:/gemini:/mock:)")
