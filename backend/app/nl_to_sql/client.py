"""Abstracted LLM client.

The rest of the app depends only on the `LLMClient` interface, so the model
provider can be swapped without touching application logic. `OpenAIClient`
talks to ANY OpenAI-compatible endpoint: OpenAI itself, or an open model served
by vLLM / LM Studio / Ollama (set OPENAI_BASE_URL + OPENAI_MODEL).

Smaller open models are less disciplined about JSON than GPT, so this client:
  * picks a JSON mode the server actually supports (see Settings.llm_json_mode),
  * extracts the JSON object from replies wrapped in prose, ``` fences, or
    <think> blocks,
  * retries once with a stricter instruction if the reply still isn't JSON.
"""
from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any

from app.config import get_settings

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
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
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
            if self._base_url is None:  # OpenAI proper
                return "json_object"
            return "json_schema" if schema else "none"
        if mode == "json_schema" and not schema:
            return "none"
        return mode

    def _messages(self, system_prompt: str, user_prompt: str) -> list[dict]:
        if self.settings.llm_merge_system_prompt:
            return [{"role": "user", "content": f"{system_prompt}\n\n---\n\n{user_prompt}"}]
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def _complete(self, messages: list[dict], mode: str, schema: dict | None, name: str) -> str:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "temperature": self.settings.llm_temperature,
            "messages": messages,
        }
        if self.settings.llm_max_tokens > 0:
            kwargs["max_tokens"] = self.settings.llm_max_tokens
        if self.settings.llm_reasoning_effort.strip():
            kwargs["reasoning_effort"] = self.settings.llm_reasoning_effort.strip()
        if mode == "json_object":
            kwargs["response_format"] = {"type": "json_object"}
        elif mode == "json_schema" and schema:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": name, "schema": schema, "strict": False},
            }
        resp = self._get_client().chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: dict | None = None,
        schema_name: str = "response",
    ) -> dict:
        mode = self._json_mode(schema)
        messages = self._messages(system_prompt, user_prompt)
        if mode == "none":
            messages[-1]["content"] += "\n\nReply with ONE JSON object only — no prose, no code fences."
        content = self._complete(messages, mode, schema, schema_name)
        parsed = extract_json(content)
        if parsed is not None:
            return parsed

        logger.warning("LLM reply was not valid JSON; retrying once. Reply head: %r", content[:200])
        retry = messages + [
            {"role": "assistant", "content": content[:4000]},
            {
                "role": "user",
                "content": "That was not a valid JSON object. Return the SAME answer as ONE valid "
                "JSON object only — no prose, no markdown fences.",
            },
        ]
        content = self._complete(retry, mode, schema, schema_name)
        parsed = extract_json(content)
        if parsed is not None:
            return parsed
        return {
            "action": "out_of_scope",
            "message": "I couldn't produce a valid response for that. Please rephrase.",
        }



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
