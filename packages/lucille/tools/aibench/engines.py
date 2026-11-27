"""The engines that stand where a model stands: scripted and OpenAI-shaped.

The scripted engine replays canned per-task transcripts, but executes every
tool call they name for real and prices the traffic honestly (bytes / 4, or
the transcript's own usage when it carries one). The openai engine drives a
minimal OpenAI-compatible chat-completions endpoint with the toolset's
schemas and reports the server's own usage counts. Both speak the same
:class:`Episode`.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tools import BYTES_PER_TOKEN, Toolset

DEFAULT_MAX_TURNS = 12


@dataclass
class Step:
    """One tool call the engine made and what came back."""

    tool: str
    arguments: dict[str, Any]
    result_text: str
    wire_bytes: int
    ok: bool

    def payload_bytes(self) -> int:
        """What this step adds to any later turn: call plus result."""
        return self.wire_bytes + len(json.dumps(self.arguments)) + len(self.tool)


@dataclass
class Usage:
    """Token counts for one episode; ``estimated`` marks bytes / 4 sums."""

    input_tokens: int
    output_tokens: int
    estimated: bool


@dataclass
class Episode:
    """One agent's whole run over one task."""

    task_id: str
    arm: str
    steps: list[Step] = field(default_factory=list)
    final_text: str = ""
    error: str | None = None
    usage: Usage | None = None
    wall_seconds: float = 0.0


def estimate_usage(
    system_bytes: int, prompt_bytes: int, steps: list[Step], final_text: str
) -> Usage:
    """Tokens for a conversation that re-sends its context every turn: the
    bytes the context carries at each turn, over four."""
    context_bytes = system_bytes + prompt_bytes
    input_bytes = context_bytes
    for step in steps:
        input_bytes += context_bytes
        context_bytes += step.payload_bytes()
    input_tokens = round(input_bytes / BYTES_PER_TOKEN)
    call_bytes = sum(len(json.dumps(s.arguments)) + len(s.tool) for s in steps)
    output_tokens = round((call_bytes + len(final_text)) / BYTES_PER_TOKEN)
    return Usage(input_tokens, output_tokens, estimated=True)


class ScriptedEngine:
    """Replays canned transcripts; the tool calls run for real.

    ``scripts/<arm>/<task>.json`` holds a list of directives: each is either
    ``{"tool": NAME, "arguments": {...}}`` or ``{"final": TEXT, "usage":
    {"input_tokens": N, "output_tokens": N}}`` (usage optional; estimated
    from the real traffic when it is absent). A missing script is an episode
    error, never a skip: it shows in the report like any other failure.
    """

    def __init__(self, scripts_dir: Path) -> None:
        self.scripts_dir = scripts_dir

    def run(
        self,
        task_id: str,
        task_prompt: str,
        system_prompt: str,
        arm: str,
        toolset: Toolset,
        max_turns: int,
    ) -> Episode:
        started = time.perf_counter()
        episode = Episode(task_id=task_id, arm=arm)
        script_path = self.scripts_dir / arm / f"{task_id}.json"
        try:
            directives: Any = json.loads(script_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            episode.error = f"script {script_path.name} for {arm}: {exc}"
            episode.usage = Usage(0, 0, estimated=True)
            episode.wall_seconds = time.perf_counter() - started
            return episode
        if not isinstance(directives, list):
            episode.error = f"script {script_path.name}: must be a list of directives"
            episode.usage = Usage(0, 0, estimated=True)
            episode.wall_seconds = time.perf_counter() - started
            return episode
        canned_usage: dict[str, Any] | None = None
        for directive in directives[: max_turns + 1]:
            if "final" in directive:
                episode.final_text = str(directive["final"])
                canned_usage = directive.get("usage")
                break
            tool = str(directive.get("tool", ""))
            arguments = dict(directive.get("arguments", {}))
            try:
                result_text = toolset.call(tool, arguments)
                episode.steps.append(
                    Step(tool, arguments, result_text, len(result_text.encode()), True)
                )
            except Exception as exc:
                message = f"[error] {exc}"
                episode.steps.append(
                    Step(tool, arguments, message, len(message), False)
                )
        if not episode.final_text and episode.error is None:
            episode.error = f"script {script_path.name}: no final answer"
        if canned_usage is not None:
            episode.usage = Usage(
                int(canned_usage.get("input_tokens", 0)),
                int(canned_usage.get("output_tokens", 0)),
                estimated=False,
            )
        else:
            episode.usage = estimate_usage(
                len(system_prompt), len(task_prompt), episode.steps, episode.final_text
            )
        episode.wall_seconds = time.perf_counter() - started
        return episode


def _post_json(
    url: str, headers: dict[str, str], body: dict[str, Any]
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request) as response:
        return dict(json.loads(response.read().decode()))


class OpenAIEngine:
    """A minimal OpenAI-compatible tool-calling loop (stdlib urllib only).

    Configure by env: ``AIBENCH_BASE_URL`` (default the OpenAI API),
    ``AIBENCH_API_KEY``, ``AIBENCH_MODEL``. One endpoint call per turn,
    contexts re-sent as the API requires, usage summed over turns.
    """

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        self.model = model
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    def run(
        self,
        task_id: str,
        task_prompt: str,
        system_prompt: str,
        arm: str,
        toolset: Toolset,
        max_turns: int,
    ) -> Episode:
        started = time.perf_counter()
        episode = Episode(task_id=task_id, arm=arm)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task_prompt},
        ]
        tools = [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in toolset.specs
        ]
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        input_tokens = 0
        output_tokens = 0
        try:
            for _ in range(max_turns + 1):
                response = _post_json(
                    f"{self.base_url}/chat/completions",
                    headers,
                    {
                        "model": self.model,
                        "messages": messages,
                        "tools": tools,
                        "temperature": 0,
                    },
                )
                usage = response.get("usage") or {}
                input_tokens += int(usage.get("prompt_tokens") or 0)
                output_tokens += int(usage.get("completion_tokens") or 0)
                message = response["choices"][0]["message"]
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.get("content"),
                        **(
                            {"tool_calls": message["tool_calls"]}
                            if message.get("tool_calls")
                            else {}
                        ),
                    }
                )
                calls = message.get("tool_calls") or []
                if not calls:
                    episode.final_text = str(message.get("content") or "")
                    break
                for call in calls:
                    function = call["function"]
                    try:
                        arguments = json.loads(function.get("arguments") or "{}")
                    except json.JSONDecodeError as exc:
                        arguments = {"_unparsed": str(exc)}
                    try:
                        result_text = toolset.call(str(function["name"]), arguments)
                        step = Step(
                            str(function["name"]),
                            arguments,
                            result_text,
                            len(result_text.encode()),
                            True,
                        )
                    except Exception as exc:
                        result_text = f"[error] {exc}"
                        step = Step(
                            str(function["name"]),
                            arguments,
                            result_text,
                            len(result_text),
                            False,
                        )
                    episode.steps.append(step)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id"),
                            "content": result_text,
                        }
                    )
            else:
                episode.error = f"turn budget {max_turns} exhausted"
        except (urllib.error.URLError, KeyError, OSError, ValueError) as exc:
            episode.error = f"openai engine: {exc}"
        episode.usage = (
            Usage(
                input_tokens,
                output_tokens,
                estimated=False,
            )
            if (input_tokens or output_tokens)
            else estimate_usage(
                len(system_prompt), len(task_prompt), episode.steps, episode.final_text
            )
        )
        episode.wall_seconds = time.perf_counter() - started
        return episode


def openai_engine_from_env() -> OpenAIEngine:
    """The engine ``--engine openai`` builds: model required, key optional
    for servers that authenticate otherwise."""
    model = os.environ.get("AIBENCH_MODEL")
    if not model:
        raise SystemExit(
            "error: --engine openai needs AIBENCH_MODEL (and AIBENCH_API_KEY "
            "unless the server needs no auth)"
        )
    return OpenAIEngine(
        model=model,
        base_url=os.environ.get("AIBENCH_BASE_URL"),
        api_key=os.environ.get("AIBENCH_API_KEY"),
    )
