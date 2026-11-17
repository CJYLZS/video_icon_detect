#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenAI 兼容 `chat/completions` 的最小客户端。

只做三件事：组装请求体、发出去、按状态码重试。**不发任何自带提示词**——调用方
传什么 `messages` 就发什么，没有隐藏的 system prompt、没有自动拼上下文或历史，
所以单次调用的费用只由调用方正文决定。

    from icon_detect import llm

    client = llm.LLMClient()                       # base_url / 模型 / key 按环境变量与 .env 解析
    reply = client.chat([{"role": "user", "content": "一句话"}])
    reply.text, reply.usage

换端点或模型不用改调用处：`client.with_model("deepseek-v4.1-flash")`、
`client.with_config(base_url="https://…/v1")`，或直接设 `AMR_BASE_URL` / `AMR_MODEL`。
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .config import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    LLMConfig,
)

Transport = Callable[[urllib.request.Request, float, str], bytes]


class LLMError(RuntimeError):
    """调用失败的基类；脚本按这一类捕获即可，不必认 HTTP 细节。"""


class LLMAuthError(LLMError):
    """401/403：key 无效或没权限，重试没有意义。"""


class LLMRequestError(LLMError):
    """400/404/422：请求本身被拒，重试没有意义。"""


class LLMEmptyResponse(LLMError):
    """200 但正文为空：接口正常返回了，只是没有内容。"""


@dataclass
class LLMResponse:
    """一次调用的结果：正文、usage、实际模型与耗时。"""

    text: str
    usage: dict[str, Any] = field(default_factory=dict)
    model: str = ""
    seconds: float = 0.0


def http_transport(request: urllib.request.Request, timeout: float, proxy: str = "") -> bytes:
    """默认传输：urllib 直连；给了 proxy 就显式走代理，否则用系统代理设置。"""
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
    opener = urllib.request.build_opener(*handlers)
    with opener.open(request, timeout=timeout) as response:
        return response.read()


def build_payload(messages: Sequence[Mapping[str, Any]], *, model: str,
                  temperature: float | None = DEFAULT_TEMPERATURE,
                  max_tokens: int | None = DEFAULT_MAX_TOKENS,
                  json_mode: bool = False,
                  extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """请求体：只放调用方给的内容；`temperature` / `max_tokens` 为 None 时不发。"""
    payload: dict[str, Any] = {
        "model": model,
        "messages": [dict(message) for message in messages],
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if extra:
        payload.update(extra)
    return payload


def parse_content(payload: Mapping[str, Any]) -> str:
    """取 first choice 的正文；兼容分片返回，空正文抛 `LLMEmptyResponse`。"""
    choices = payload.get("choices") or []
    content = (choices[0].get("message") or {}).get("content") if choices else ""
    if isinstance(content, list):  # 兼容分片返回
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    text = (content or "").strip()
    if not text:
        raise LLMEmptyResponse(
            "模型返回空内容：" + json.dumps(payload, ensure_ascii=False)[:300])
    return text


def parse_json_object(raw: str) -> dict:
    """把可能带代码围栏或前后废话的回复读成 dict。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    left, right = text.find("{"), text.rfind("}")
    if left < 0 or right < 0:
        raise LLMError(f"模型没有返回 JSON：{raw[:200]!r}")
    return json.loads(text[left:right + 1])


def format_usage(usage: Mapping[str, Any] | None) -> str:
    """把 usage 压成一行：prompt 总量、其中命中缓存的部分、completion。"""
    if not usage:
        return ""
    prompt = usage.get("prompt_tokens", 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens") or details.get("cached_read_tokens") or 0
    completion = usage.get("completion_tokens", 0)
    return f"prompt {prompt}（缓存 {cached}）／completion {completion}"


class LLMClient:
    """持有一份 `LLMConfig` 的客户端；`with_*` 派生新实例，原实例不变。"""

    def __init__(self, config: LLMConfig | None = None, *,
                 transport: Transport | None = None,
                 sleep: Callable[[float], None] | None = None) -> None:
        self.config = config or LLMConfig.from_env()
        self._transport = transport or http_transport
        self._sleep = sleep or time.sleep

    @property
    def model(self) -> str:
        return self.config.model

    @property
    def base_url(self) -> str:
        return self.config.base_url

    def with_config(self, **changes: Any) -> "LLMClient":
        return LLMClient(self.config.replace(**changes),
                         transport=self._transport, sleep=self._sleep)

    def with_model(self, model: str) -> "LLMClient":
        return self.with_config(model=model)

    def chat(self, messages: Sequence[Mapping[str, Any]], *,
             model: str | None = None, temperature: float | None = None,
             max_tokens: int | None = None, timeout: float | None = None,
             proxy: str | None = None, json_mode: bool | None = None,
             extra: Mapping[str, Any] | None = None,
             usage_sink: dict | None = None, retries: int = 4) -> LLMResponse:
        """发一次请求；5xx、超时、连接错误重试，4xx 直接抛。"""
        config = self.config.replace(
            model=model, temperature=temperature, max_tokens=max_tokens,
            timeout=timeout, proxy=proxy, json_mode=json_mode, extra=extra,
        )
        key = config.require_key()
        url = config.base_url.rstrip("/") + "/chat/completions"
        attempts = max(1, retries)
        json_mode_on = config.json_mode
        started = time.perf_counter()
        last_error: Exception | None = None
        data: dict[str, Any] = {}
        usage: dict[str, Any] = {}
        text = ""

        for attempt in range(attempts):
            request = urllib.request.Request(
                url,
                data=json.dumps(
                    build_payload(messages, model=config.model,
                                  temperature=config.temperature,
                                  max_tokens=config.max_tokens,
                                  json_mode=json_mode_on, extra=config.extra),
                    ensure_ascii=False).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {key}"},
            )
            try:
                data = json.loads(self._transport(
                    request, config.timeout, config.proxy).decode("utf-8"))
                usage = data.get("usage") or {}
                if usage_sink is not None:
                    usage_sink.update(usage)
                text = parse_content(data)
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:500]
                if exc.code in (401, 403):
                    raise LLMAuthError(
                        f"鉴权失败（HTTP {exc.code}）：{detail}；先查 AMR_API_KEY") from exc
                if exc.code == 400 and json_mode_on:  # 有的兼容接口不认 response_format
                    json_mode_on = False
                    last_error = exc
                    continue
                if exc.code in (400, 404, 422):
                    raise LLMRequestError(
                        f"请求被拒（HTTP {exc.code}）：{detail}") from exc
                last_error = exc
            except json.JSONDecodeError as exc:
                raise LLMError(f"响应不是 JSON：{exc}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
            if attempt < attempts - 1:
                self._sleep(min(1.5 * (2 ** attempt), 8))
        else:
            raise LLMError(f"调用失败（重试 {attempts} 次）：{last_error}")

        usage = usage or data.get("usage") or {}
        return LLMResponse(text=text, usage=usage, model=config.model,
                           seconds=round(time.perf_counter() - started, 1))

    def complete(self, prompt: str, *, system: str | None = None,
                 **overrides: Any) -> LLMResponse:
        """单轮问答；`system` 只在调用方显式给出时才发。"""
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages, **overrides)

    def chat_json(self, messages: Sequence[Mapping[str, Any]],
                  **overrides: Any) -> tuple[dict, LLMResponse]:
        """要 JSON：开 `response_format`，回来顺手解析成 dict。"""
        response = self.chat(messages, json_mode=True, **overrides)
        return parse_json_object(response.text), response


def chat_completion(messages: Sequence[Mapping[str, Any]], *,
                    model: str | None = None, base_url: str | None = None,
                    api_key: str | None = None,
                    temperature: float | None = None,
                    max_tokens: int | None = None,
                    timeout: float | None = None, proxy: str | None = None,
                    json_mode: bool | None = None,
                    extra: Mapping[str, Any] | None = None,
                    usage_sink: dict | None = None, retries: int = 4,
                    config: LLMConfig | None = None,
                    transport: Transport | None = None) -> str:
    """一次性调用，只要正文；参数留空时按 环境变量 → `.env` → 默认值 解析。"""
    base = config or LLMConfig.from_env()
    client = LLMClient(base.replace(model=model or None, base_url=base_url or None,
                                    api_key=api_key or None),
                       transport=transport)
    return client.chat(messages, temperature=temperature, max_tokens=max_tokens,
                       timeout=timeout, proxy=proxy, json_mode=json_mode,
                       extra=extra, usage_sink=usage_sink, retries=retries).text
