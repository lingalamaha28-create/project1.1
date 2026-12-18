"""LLM backends behind one small interface.

Default is a free local model through Ollama (configs/settings.yaml -> llm). Every call is
temperature 0, uses JSON-schema constrained output for structured nodes, is cached by input
hash, and logs tokens and latency so cost per memo can be reported.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from signalscout.agent.cache import cached
from signalscout.config import get_logger, settings

log = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    cache_hits: int = 0
    by_node: dict = field(default_factory=dict)

    def add(self, node: str, inp: int, out: int, secs: float, hit: bool) -> None:
        self.calls += 1
        self.input_tokens += inp
        self.output_tokens += out
        self.seconds += secs
        self.cache_hits += int(hit)
        n = self.by_node.setdefault(node, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0})
        n["calls"] += 1
        n["input_tokens"] += inp
        n["output_tokens"] += out
        n["seconds"] = round(n["seconds"] + secs, 2)


class LLM(Protocol):
    name: str
    usage: Usage

    def structured(self, node: str, system: str, user: str, schema: type[T]) -> T: ...
    def text(self, node: str, system: str, user: str) -> str: ...


class LLMError(RuntimeError):
    pass


class OllamaLLM:
    """Local model served by Ollama (https://ollama.com). Free, runs on a laptop."""

    def __init__(self, model: str, host: str | None = None, num_ctx: int = 8192, timeout: int = 600):
        self.model = model
        self.name = f"ollama/{model}"
        self.host = (host or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
        if not self.host.startswith("http"):
            self.host = "http://" + self.host
        self.num_ctx, self.timeout = num_ctx, timeout
        self.usage = Usage()

    def _chat(self, node: str, system: str, user: str, fmt: dict | None) -> str:
        key = {"model": self.model, "system": system, "user": user, "fmt": fmt, "ctx": self.num_ctx}
        t0 = time.monotonic()
        hit = True

        def go():
            nonlocal hit
            hit = False
            body = {"model": self.model, "stream": False,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": user}],
                    "options": {"temperature": 0, "seed": 0, "num_ctx": self.num_ctx}}
            if fmt is not None:
                body["format"] = fmt
            try:
                r = requests.post(f"{self.host}/api/chat", json=body, timeout=self.timeout)
                r.raise_for_status()
            except requests.RequestException as e:
                raise LLMError(f"Ollama call failed ({self.host}): {e}") from e
            j = r.json()
            return {"content": j["message"]["content"], "in": j.get("prompt_eval_count", 0),
                    "out": j.get("eval_count", 0)}
        res = cached("llm", key, go)
        self.usage.add(node, 0 if hit else res["in"], 0 if hit else res["out"],
                       time.monotonic() - t0, hit)
        return res["content"]

    def structured(self, node, system, user, schema):
        raw = self._chat(node, system, user, schema.model_json_schema())
        try:
            return schema.model_validate_json(raw)
        except ValidationError:
            # one repair attempt: show the model its own output and the errors
            fixed = self._chat(node, system, user + "\n\nYour previous answer was not valid JSON for "
                               "the schema. Return only valid JSON.\nPrevious answer:\n" + raw,
                               schema.model_json_schema())
            try:
                return schema.model_validate_json(fixed)
            except ValidationError as e:
                raise LLMError(f"{node}: model output did not match schema: {e}") from e

    def text(self, node, system, user):
        return self._chat(node, system, user, None)


class FakeLLM:
    """Deterministic stand-in for tests and offline demos. `responses` maps node -> callable
    (system, user) -> dict|str."""

    def __init__(self, responses: dict):
        self.name = "fake"
        self.responses = responses
        self.usage = Usage()

    def structured(self, node, system, user, schema):
        self.usage.add(node, len(user) // 4, 50, 0.0, False)
        return schema.model_validate(self.responses[node](system, user))

    def text(self, node, system, user):
        self.usage.add(node, len(user) // 4, 200, 0.0, False)
        return self.responses[node](system, user)


def get_llm() -> LLM:
    cfg = settings()["llm"]
    if cfg["provider"] == "ollama":
        return OllamaLLM(cfg["model"], cfg.get("host"), cfg.get("num_ctx", 8192))
    raise ValueError(f"unknown llm.provider {cfg['provider']!r}")


def dumps(x) -> str:
    return json.dumps(x, indent=1, default=str)
