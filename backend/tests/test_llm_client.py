"""LLM client — adapts to what a model server accepts (offline, fake server)."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import openai
import pytest

from app.config import get_settings
from app.nl_to_sql.client import OpenAIClient, extract_json


def _reject(message: str, status: int = 400):
    req = httpx.Request("POST", "http://server/v1/chat/completions")
    cls = openai.BadRequestError if status == 400 else openai.UnprocessableEntityError
    return cls(message, response=httpx.Response(status, request=req), body=None)


class FakeServer:
    """Rejects requests by rule; records what was sent."""

    def __init__(self, rules, reply='{"ok": true}', reasoning=None):
        self.rules, self.reply, self.reasoning, self.calls = rules, reply, reasoning, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        for test, message in self.rules:
            if test(kw):
                raise _reject(message)
        msg = SimpleNamespace(content=self.reply, reasoning_content=self.reasoning)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


@pytest.fixture
def settings(monkeypatch):
    s = get_settings()
    for k, v in {"openai_base_url": "http://server/v1", "openai_model": "gemma-4-26b-a4b-it",
                 "llm_json_mode": "auto", "llm_reasoning_effort": "", "llm_max_tokens": 0,
                 "llm_merge_system_prompt": False, "llm_extra_body": ""}.items():
        monkeypatch.setattr(s, k, v)
    return s


def _client(server, model=None):
    c = OpenAIClient(model=model)
    c._client = server
    return c


SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}}


def test_rejected_reasoning_effort_is_dropped_and_remembered(settings):
    settings.llm_reasoning_effort = "none"
    srv = FakeServer([(lambda k: "reasoning_effort" in k, "Unrecognized request argument: reasoning_effort")])
    c = _client(srv)
    assert c.generate_json("sys", "q", SCHEMA) == {"ok": True}
    assert c.generate_json("sys", "q", SCHEMA) == {"ok": True}
    assert len(srv.calls) == 3  # one rejection, then never sent again


def test_json_mode_steps_down_until_the_server_accepts(settings):
    srv = FakeServer([(lambda k: "response_format" in k, "response_format json_schema is not supported")])
    c = _client(srv)
    assert c.generate_json("sys", "q", SCHEMA) == {"ok": True}
    sent = srv.calls[-1]
    assert "response_format" not in sent and "ONE JSON object" in sent["messages"][-1]["content"]


def test_lm_studio_rejects_json_object_and_text_mode_is_used(settings):
    settings.llm_json_mode = "json_object"
    srv = FakeServer([(lambda k: (k.get("response_format") or {}).get("type") == "json_object",
                       "'response_format.type' must be 'json_schema' or 'text'")])
    assert _client(srv).generate_json("sys", "q") == {"ok": True}


def test_system_role_is_merged_when_the_template_has_none(settings):
    srv = FakeServer([(lambda k: any(m["role"] == "system" for m in k["messages"]),
                       "System role not supported")])
    assert _client(srv).generate_json("SYSTEM RULES", "q", SCHEMA) == {"ok": True}
    msgs = srv.calls[-1]["messages"]
    assert [m["role"] for m in msgs] == ["user"] and msgs[0]["content"].startswith("SYSTEM RULES")


def test_openai_reasoning_models_get_their_parameters(settings):
    settings.openai_base_url, settings.llm_max_tokens = "", 2000
    srv = FakeServer([])
    _client(srv, model="o4-mini").generate_json("sys", "q")
    sent = srv.calls[0]
    assert "temperature" not in sent and sent["max_completion_tokens"] == 2000 and "max_tokens" not in sent


def test_temperature_and_max_tokens_rejections_adapt(settings):
    settings.llm_max_tokens = 500
    srv = FakeServer([
        (lambda k: "temperature" in k, "Unsupported value: 'temperature' does not support 0.1 with this model."),
        (lambda k: "max_tokens" in k, "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."),
    ])
    assert _client(srv).generate_json("sys", "q") == {"ok": True}
    assert srv.calls[-1]["max_completion_tokens"] == 500


def test_extra_body_is_sent_for_server_options(settings):
    settings.llm_extra_body = '{"chat_template_kwargs": {"enable_thinking": false}}'
    srv = FakeServer([])
    _client(srv).generate_json("sys", "q")
    assert srv.calls[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}


def test_context_length_error_is_explained_not_retried(settings):
    srv = FakeServer([(lambda k: True, "This model's maximum context length is 8192 tokens")])
    with pytest.raises(RuntimeError, match="context window"):
        _client(srv).generate_json("sys", "q", SCHEMA)
    assert len(srv.calls) == 1


def test_unrelated_errors_still_surface(settings):
    srv = FakeServer([(lambda k: True, "invalid model id")])
    with pytest.raises(openai.BadRequestError):
        _client(srv).generate_json("sys", "q")
    assert len(srv.calls) == 1  # not about a field: no guessing, no retries


def test_gemma4_thought_channel_is_stripped():
    reply = '<|channel>thought\nThe user wants {a count}. Use {"x": 1}?<channel|>{"intent": "data"}'
    assert extract_json(reply) == {"intent": "data"}
    assert extract_json('<|think|>{"intent": "chat"}') == {"intent": "chat"}


def test_answer_only_in_reasoning_field_is_used(settings):
    srv = FakeServer([], reply="", reasoning='{"ok": true}')
    assert _client(srv).generate_json("sys", "q") == {"ok": True}


def test_thinking_mode_only_for_thinking_steps(settings, monkeypatch):
    from app.nl_to_sql.client import llm_step
    monkeypatch.setattr(settings, "llm_thinking_steps", "reason", raising=False)
    monkeypatch.setattr(settings, "llm_thinking_body",
                        '{"chat_template_kwargs": {"enable_thinking": true}}', raising=False)
    settings.llm_extra_body = '{"chat_template_kwargs": {"enable_thinking": false}, "top_k": 20}'
    srv = FakeServer([])
    c = _client(srv)
    c.generate_json("sys", "q")
    with llm_step("reason"):
        c.generate_json("sys", "q")
    with llm_step("plan"):
        c.generate_json("sys", "q")
    assert srv.calls[0]["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False
    assert srv.calls[1]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": True}, "top_k": 20}
    assert srv.calls[2]["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False


def test_thinking_via_reasoning_effort(settings, monkeypatch):
    from app.nl_to_sql.client import llm_step
    monkeypatch.setattr(settings, "llm_thinking_steps", "reason", raising=False)
    monkeypatch.setattr(settings, "llm_thinking_body", '{"reasoning_effort": "high"}', raising=False)
    settings.llm_reasoning_effort = "none"
    srv = FakeServer([])
    with llm_step("reason"):
        _client(srv).generate_json("sys", "q")
    assert srv.calls[0]["reasoning_effort"] == "high"
