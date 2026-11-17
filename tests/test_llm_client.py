"""`src/icon_detect/llm/` 的纯函数与重试策略测试（不联网，传输层注入假实现）。"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from icon_detect import llm  # noqa: E402
from icon_detect.llm import config as config_mod  # noqa: E402


def make_response(text: str = "好的", usage: dict | None = None) -> bytes:
    payload: dict = {"choices": [{"message": {"content": text}}]}
    if usage is not None:
        payload["usage"] = usage
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def http_error(code: int, body: bytes = b"bad request") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test/v1", code, "err", {}, io.BytesIO(body))


class Recorder:
    """按顺序返回预设结果，并记录每次请求的 (payload, timeout, proxy)。"""

    def __init__(self, results: list) -> None:
        self.results = list(results)
        self.requests: list[tuple[dict, float, str]] = []

    def __call__(self, request, timeout, proxy):
        self.requests.append((json.loads(request.data.decode("utf-8")), timeout, proxy))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def make_client(results: list, **config):
    transport = Recorder(results)
    sleeps: list[float] = []
    base = llm.LLMConfig(base_url="https://example.test/v1", model="m1",
                         api_key="sk-test", **config)
    client = llm.LLMClient(base, transport=transport, sleep=sleeps.append)
    return client, transport, sleeps


# ---------------------------------------------------------------- 配置解析

def clear_env(monkeypatch):
    for name in ("AMR_API_KEY", "API_KEY", "AMR_BASE_URL", "AMR_API_BASE",
                 "API_BASE_URL", "AMR_MODEL", "AMR_GEN_MODEL"):
        monkeypatch.delenv(name, raising=False)


def test_parse_env_text_reads_assignments_and_skips_junk():
    text = "\n".join([
        "# 注释",
        "AMR_API_KEY=sk-file",
        ' AMR_BASE_URL = "https://file.example/v1" ',
        "没有等号的行",
        "",
        "AMR_MODEL='file-model'",
    ])
    assert llm.parse_env_text(text) == {
        "AMR_API_KEY": "sk-file",
        "AMR_BASE_URL": "https://file.example/v1",
        "AMR_MODEL": "file-model",
    }


def test_config_precedence_explicit_over_env_over_dotenv(monkeypatch):
    clear_env(monkeypatch)
    monkeypatch.setattr(config_mod, "dotenv",
                        lambda path=None: {"AMR_API_KEY": "from-file",
                                           "AMR_BASE_URL": "https://file.example/v1",
                                           "AMR_MODEL": "file-model"})

    config = llm.LLMConfig.from_env()
    assert (config.api_key, config.base_url, config.model) == (
        "from-file", "https://file.example/v1", "file-model")

    monkeypatch.setenv("AMR_MODEL", "env-model")
    monkeypatch.setenv("AMR_BASE_URL", "https://env.example/v1")
    config = llm.LLMConfig.from_env()
    assert (config.base_url, config.model) == ("https://env.example/v1", "env-model")

    config = llm.LLMConfig.from_env(base_url="https://arg/v1", model="arg-model",
                                    api_key="sk-arg")
    assert (config.base_url, config.model, config.api_key) == (
        "https://arg/v1", "arg-model", "sk-arg")


def test_config_defaults_apply_when_nothing_is_set(monkeypatch):
    clear_env(monkeypatch)
    monkeypatch.setattr(config_mod, "dotenv", lambda path=None: {})
    config = llm.LLMConfig.from_env()
    assert config.base_url == llm.DEFAULT_BASE_URL
    assert config.model == llm.DEFAULT_MODEL
    assert config.api_key == ""
    with pytest.raises(llm.LLMConfigError):
        llm.resolve_api_key("")
    with pytest.raises(llm.LLMConfigError):
        config.require_key()


def test_replace_ignores_none_and_keeps_original():
    config = llm.LLMConfig(base_url="https://a/v1", model="m1")
    other = config.replace(model="m2", temperature=None)
    assert other.model == "m2" and other.temperature == config.temperature
    assert config.model == "m1"


# ---------------------------------------------------------------- 请求体

def test_payload_carries_only_caller_messages():
    messages = [{"role": "user", "content": "写一句"}]
    payload = llm.build_payload(messages, model="m")
    assert payload["messages"] == messages
    assert [item["role"] for item in payload["messages"]] == ["user"]
    assert payload["temperature"] == 1.0
    assert payload["max_tokens"] == 6000
    assert "response_format" not in payload


def test_payload_omits_none_fields_and_merges_extra():
    payload = llm.build_payload([], model="m", temperature=None, max_tokens=None,
                                json_mode=True, extra={"top_p": 0.5})
    assert payload == {"model": "m", "messages": [],
                       "response_format": {"type": "json_object"}, "top_p": 0.5}


def test_parse_content_joins_parts_and_rejects_empty():
    assert llm.parse_content(
        {"choices": [{"message": {"content": [{"text": "a"}, {"text": "b"}]}}]}) == "ab"
    with pytest.raises(llm.LLMEmptyResponse):
        llm.parse_content({"choices": []})


def test_parse_json_object_strips_fences_and_rejects_plain_text():
    assert llm.parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json_object('前置说明 {"a": 2} 尾注') == {"a": 2}
    with pytest.raises(llm.LLMError):
        llm.parse_json_object("没有 JSON")


# ---------------------------------------------------------------- 调用与重试

def test_chat_returns_text_usage_and_retries_server_errors():
    client, transport, sleeps = make_client([
        http_error(500), http_error(502),
        make_response("ok", {"prompt_tokens": 10, "completion_tokens": 2}),
    ])
    response = client.chat([{"role": "user", "content": "hi"}])
    assert response.text == "ok"
    assert response.usage["prompt_tokens"] == 10
    assert response.model == "m1"
    assert len(transport.requests) == 3
    assert sleeps == [1.5, 3.0]


def test_network_errors_are_retried():
    client, transport, _ = make_client([urllib.error.URLError("boom"), make_response("ok")])
    assert client.chat([{"role": "user", "content": "hi"}]).text == "ok"
    assert len(transport.requests) == 2


def test_retries_are_bounded():
    client, transport, _ = make_client([http_error(503)] * 4)
    with pytest.raises(llm.LLMError):
        client.chat([{"role": "user", "content": "hi"}])
    assert len(transport.requests) == 4


def test_auth_error_is_not_retried():
    client, transport, _ = make_client([http_error(401)])
    with pytest.raises(llm.LLMAuthError):
        client.chat([{"role": "user", "content": "hi"}])
    assert len(transport.requests) == 1


def test_rejected_request_is_not_retried():
    client, transport, _ = make_client([http_error(422)])
    with pytest.raises(llm.LLMRequestError):
        client.chat([{"role": "user", "content": "hi"}])
    assert len(transport.requests) == 1


def test_json_mode_drops_response_format_when_endpoint_rejects_it():
    client, transport, _ = make_client([http_error(400), make_response('{"a": 1}')])
    response = client.chat([{"role": "user", "content": "hi"}], json_mode=True)
    assert "response_format" in transport.requests[0][0]
    assert "response_format" not in transport.requests[1][0]
    assert response.text == '{"a": 1}'


def test_usage_sink_and_format_usage():
    sink: dict = {}
    client, _, _ = make_client([make_response("ok", {
        "prompt_tokens": 364, "completion_tokens": 600,
        "prompt_tokens_details": {"cached_tokens": 128, "cached_read_tokens": 0},
    })])
    client.chat([{"role": "user", "content": "hi"}], usage_sink=sink)
    assert sink["prompt_tokens"] == 364
    assert llm.format_usage(sink) == "prompt 364（缓存 128）／completion 600"
    assert llm.format_usage({"prompt_tokens": 86, "completion_tokens": 332,
                             "prompt_tokens_details": {"cached_read_tokens": 0}}) == (
        "prompt 86（缓存 0）／completion 332")
    assert llm.format_usage({}) == ""


def test_empty_content_raises_but_still_reports_usage():
    empty = json.dumps({"choices": [{"message": {"content": ""}}],
                        "usage": {"prompt_tokens": 7, "completion_tokens": 0}},
                       ensure_ascii=False).encode("utf-8")
    client, transport, _ = make_client([empty])
    sink: dict = {}
    with pytest.raises(llm.LLMEmptyResponse):
        client.chat([{"role": "user", "content": "hi"}], usage_sink=sink)
    assert len(transport.requests) == 1  # 空正文不算可重试错误
    assert sink["prompt_tokens"] == 7


def test_with_model_derives_new_client():
    client, _, _ = make_client([make_response("ok")])
    other = client.with_model("m2")
    assert client.model == "m1" and other.model == "m2"
    assert other.base_url == client.base_url


def test_complete_sends_no_system_prompt_unless_given():
    client, transport, _ = make_client([make_response("ok")])
    client.complete("写一句")
    assert transport.requests[0][0]["messages"] == [{"role": "user", "content": "写一句"}]

    client2, transport2, _ = make_client([make_response("ok")])
    client2.complete("写一句", system="你是助手")
    assert [item["role"] for item in transport2.requests[0][0]["messages"]] == [
        "system", "user"]


def test_chat_json_returns_parsed_object():
    client, _, _ = make_client([make_response('```json\n{"a": 1}\n```')])
    data, response = client.chat_json([{"role": "user", "content": "hi"}])
    assert data == {"a": 1}
    assert response.text.startswith("```")


def test_chat_completion_reads_configuration_from_environment(monkeypatch):
    monkeypatch.setenv("AMR_API_KEY", "sk-env")
    monkeypatch.setenv("AMR_MODEL", "env-model")
    transport = Recorder([make_response("ok")])
    text = llm.chat_completion([{"role": "user", "content": "x"}], transport=transport)
    assert text == "ok"
    payload, timeout, proxy = transport.requests[0]
    assert payload["model"] == "env-model"
    assert timeout == llm.DEFAULT_TIMEOUT
    assert proxy == ""
