"""Abstracted LLM client.

The rest of the app depends only on the `LLMClient` interface, so the model
provider can be swapped without touching application logic. `OpenAIClient`
talks to ANY OpenAI-compatible endpoint: OpenAI itself, or an open model served
by vLLM / LM Studio / Ollama (set OPENAI_BASE_URL + OPENAI_MODEL).

Smaller open models are less disciplined about JSON than GPT, so this client:
  * picks a JSON mode the server actually supports (see Settings.llm_json_mode),
  * extracts the JSON object from replies wrapped in prose, ``` fences,
    <think> blocks or Gemma 4 thought channels (<|channel>thought … <channel|>),
  * retries once with a stricter instruction if the reply still isn't JSON.

Servers differ in which request fields they accept. When a server rejects one
(HTTP 400/422), the client adapts and remembers it for later calls instead of
failing every request:
  reasoning_effort → dropped;  response_format → json_schema, then json_object,
  then plain text;  temperature → dropped (reasoning models);  max_tokens →
  max_completion_tokens;  system role → merged into the user turn (Gemma 3);
  extra body → dropped. A context-length error is raised with a clear message.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
from contextlib import contextmanager
from abc import ABC, abstractmethod
from typing import Any

from app.config import get_settings

# Which pipeline step is calling the model (set with `llm_step`). Steps listed in
# LLM_THINKING_STEPS get the server's thinking mode (LLM_THINKING_BODY).
_STEP: contextvars.ContextVar[str] = contextvars.ContextVar("llm_step", default="")


@contextmanager
def llm_step(name: str):
    """Mark the model calls inside this block as belonging to pipeline step `name`."""
    token = _STEP.set(name)
    try:
        yield
    finally:
        _STEP.reset(token)


def _deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out

logger = logging.getLogger(__name__)


class LLMClient(ABC):
    @abstractmethod
    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: dict | None = None,
        schema_name: str = "response",
    ) -> dict:
        """Return the model's response parsed as a JSON object.

        `schema` (a JSON Schema for the expected object) is optional; clients
        that support structured outputs use it to constrain the reply."""



# --------------------------------------------------------------------------- #
# JSON extraction (shared, unit-tested)
# --------------------------------------------------------------------------- #
_THINK_RE = re.compile(
    r"<think>.*?</think>"                       # Qwen / DeepSeek style
    r"|<\|channel\|?>\s*thought.*?<\|?channel\|>"  # Gemma 4 thought channel
    r"|<\|think\|>",                             # stray Gemma 4 think token
    re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> dict | None:
    """Best-effort: pull a JSON object out of a model reply. None if impossible."""
    if not text:
        return None
    s = _THINK_RE.sub("", text).strip()
    candidates = [s]
    candidates += [m.strip() for m in _FENCE_RE.findall(s)]
    for c in candidates:
        try:
            val = json.loads(c)
            if isinstance(val, dict):
                return val
        except (json.JSONDecodeError, ValueError):
            pass
    # Scan for the first balanced {...} (string-aware), then try to parse it.
    start = s.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    chunk = s[start : i + 1]
                    try:
                        val = json.loads(chunk)
                        if isinstance(val, dict):
                            return val
                    except (json.JSONDecodeError, ValueError):
                        # Common small-model slip: trailing commas.
                        try:
                            val = json.loads(re.sub(r",\s*([}\]])", r"\1", chunk))
                            if isinstance(val, dict):
                                return val
                        except (json.JSONDecodeError, ValueError):
                            pass
                    break
        start = s.find("{", start + 1)
    return None


class OpenAIClient(LLMClient):
    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        settings = get_settings()
        self.settings = settings
        self.model = model or settings.openai_model
        self._api_key = api_key or settings.openai_api_key
        self._base_url = settings.openai_base_url.strip() or None
        self._client = None
        # What this server rejected (learned at runtime, kept for later calls).
        self._unsupported: set[str] = set()
        self._rejected_modes: set[str] = set()
        if self._base_url is None and _REASONING_MODEL_RE.search(self.model):
            # OpenAI reasoning models: fixed temperature, max_completion_tokens.
            self._unsupported |= {"temperature", "max_tokens"}

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                api_key=self._api_key or "not-needed",
                base_url=self._base_url,
                timeout=self.settings.llm_timeout_seconds,
            )
        return self._client

    def _json_mode(self, schema: dict | None) -> str:
        mode = (self.settings.llm_json_mode or "auto").lower()
        if mode == "auto":
            mode = "json_object" if self._base_url is None else ("json_schema" if schema else "none")
        if mode == "json_schema" and not schema:
            mode = "none"
        # Step down past modes this server rejected.
        order = ["json_schema", "json_object", "none"]
        while mode in self._rejected_modes and mode != "none":
            mode = order[order.index(mode) + 1]
        return mode

    def _messages(self, system_prompt: str, user_prompt: str) -> list[dict]:
        if self.settings.llm_merge_system_prompt or "system" in self._unsupported:
            return [{"role": "user", "content": f"{system_prompt}\n\n---\n\n{user_prompt}"}]
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def _extra_body(self) -> dict | None:
        raw = self.settings.llm_extra_body.strip()
        if not raw or "extra_body" in self._unsupported:
            return None
        try:
            val = json.loads(raw)
            return val if isinstance(val, dict) else None
        except json.JSONDecodeError:
            logger.warning("LLM_EXTRA_BODY is not valid JSON; ignored")
            return None

    def _kwargs(self, messages: list[dict], mode: str, schema: dict | None, name: str) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages}
        if "temperature" not in self._unsupported:
            kwargs["temperature"] = self.settings.llm_temperature
        if self.settings.llm_max_tokens > 0:
            key = "max_completion_tokens" if "max_tokens" in self._unsupported else "max_tokens"
            kwargs[key] = self.settings.llm_max_tokens
        effort = self.settings.llm_reasoning_effort.strip()
        if effort and "reasoning_effort" not in self._unsupported:
            kwargs["reasoning_effort"] = effort
        if mode == "json_object":
            kwargs["response_format"] = {"type": "json_object"}
        elif mode == "json_schema" and schema:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": name, "schema": schema, "strict": False},
            }
        extra = self._extra_body()
        if extra:
            kwargs["extra_body"] = extra
        think = self._thinking()
        if think:
            # reasoning_effort is a top-level field (OpenAI, LM Studio); the rest is server-specific.
            if "reasoning_effort" in think:
                effort = think.pop("reasoning_effort")
                if "reasoning_effort" not in self._unsupported:
                    kwargs["reasoning_effort"] = effort
            if think and "extra_body" not in self._unsupported:
                kwargs["extra_body"] = _deep_merge(kwargs.get("extra_body") or {}, think)
        return kwargs

    def _thinking(self) -> dict | None:
        """The thinking-mode fields for the current step, if it is a thinking step."""
        step = _STEP.get()
        steps = {x.strip() for x in (self.settings.llm_thinking_steps or "").split(",") if x.strip()}
        if not step or step not in steps:
            return None
        try:
            body = json.loads(self.settings.llm_thinking_body or "{}")
        except json.JSONDecodeError:
            logger.warning("LLM_THINKING_BODY is not valid JSON; ignored")
            return None
        return dict(body) if isinstance(body, dict) and body else None

    def _adapt(self, error_text: str, kwargs: dict[str, Any], mode: str) -> bool:
        """Learn from a rejected request. True if something was changed (retry)."""
        t = error_text.lower()
        if _CONTEXT_RE.search(t):
            return False
        options = [
            ("reasoning_effort", "reasoning_effort" in kwargs, ("reasoning",)),
            ("response_format", "response_format" in kwargs,
             ("response_format", "json_schema", "json_object", "structured", "guided", "grammar", "schema")),
            ("temperature", "temperature" in kwargs, ("temperature",)),
            ("max_tokens", "max_tokens" in kwargs, ("max_tokens", "max_completion_tokens")),
            ("system", any(m.get("role") == "system" for m in kwargs["messages"]), ("system",)),
            ("extra_body", "extra_body" in kwargs, ("chat_template_kwargs", "extra", "unexpected", "unrecognized")),
        ]
        named = [o for o in options if o[1] and any(w in t for w in o[2])]
        # Unnamed rejection: only when it is clearly about an unsupported field.
        generic = [o for o in options if o[1]] if _PARAM_ERR_RE.search(t) else []
        pick = (named or generic or [None])[0]
        if pick is None:
            return False
        what = pick[0]
        if what == "response_format":
            self._rejected_modes.add(mode)
        else:
            self._unsupported.add(what)
        logger.warning("Model server rejected %s; adapting (%s). Server said: %s",
                       what, "stepping down the JSON mode" if what == "response_format" else "not sending it",
                       error_text[:200])
        return True

    def _complete(self, system_prompt: str, user_prompt: str, schema: dict | None, name: str,
                  history: list[dict] | None = None) -> str:
        """One request, adapting to what the server accepts (at most 6 tries)."""
        from openai import BadRequestError, UnprocessableEntityError

        for _ in range(6):
            mode = self._json_mode(schema)
            messages = self._messages(system_prompt, user_prompt)
            if mode == "none":
                messages[-1]["content"] += "\n\nReply with ONE JSON object only — no prose, no code fences."
            messages += history or []
            kwargs = self._kwargs(messages, mode, schema, name)
            try:
                resp = self._get_client().chat.completions.create(**kwargs)
            except (BadRequestError, UnprocessableEntityError) as exc:
                text = str(getattr(exc, "message", "") or exc)
                if _CONTEXT_RE.search(text.lower()):
                    raise RuntimeError(
                        "The prompt is longer than the model's context window. Serve the model with a "
                        "larger context (at least 16k tokens; e.g. vLLM --max-model-len 16384).") from exc
                if not self._adapt(text, kwargs, mode):
                    raise
                continue
            msg = resp.choices[0].message
            content = msg.content or ""
            if not content.strip():
                # Some servers put everything in a separate reasoning field.
                content = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""
            return content
        raise RuntimeError("The model server kept rejecting the request; check the LLM_* settings.")

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: dict | None = None,
        schema_name: str = "response",
    ) -> dict:
        content = self._complete(system_prompt, user_prompt, schema, schema_name)
        parsed = extract_json(content)
        if parsed is not None:
            return parsed

        logger.warning("LLM reply was not valid JSON; retrying once. Reply head: %r", content[:200])
        retry = [
            {"role": "assistant", "content": content[:4000]},
            {
                "role": "user",
                "content": "That was not a valid JSON object. Return the SAME answer as ONE valid "
                "JSON object only — no prose, no markdown fences.",
            },
        ]
        content = self._complete(system_prompt, user_prompt, schema, schema_name, history=retry)
        parsed = extract_json(content)
        if parsed is not None:
            return parsed
        return {
            "action": "out_of_scope",
            "message": "I couldn't produce a valid response for that. Please rephrase.",
        }


_CONTEXT_RE = re.compile(r"context length|context window|maximum context|too many tokens|prompt is too long|"
                         r"max_model_len|exceeds the (model|maximum)", re.I)
_PARAM_ERR_RE = re.compile(r"unsupported|not supported|unrecognized|unrecognised|unknown (field|param|argument)|"
                           r"extra (fields|inputs) not permitted|invalid (param|field|argument)|not allowed", re.I)
_REASONING_MODEL_RE = re.compile(r"^(o\d|gpt-5)", re.I)


_client: LLMClient | None = None
_explorer_client: LLMClient | None = None


def get_llm_client() -> LLMClient:
    global _client
    if _client is None:
        _client = OpenAIClient()
    return _client


def get_explorer_llm() -> LLMClient:
    """A (possibly stronger) model used for Explorer idea generation."""
    global _explorer_client
    if _explorer_client is None:
        settings = get_settings()
        model = settings.openai_explorer_model.strip() or settings.openai_model
        _explorer_client = OpenAIClient(model=model)
    return _explorer_client


def set_llm_client(client: LLMClient) -> None:
    """Used by tests to inject a fake client."""
    global _client
    _client = client
