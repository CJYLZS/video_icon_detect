#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""接口端点配置：base_url、模型与 key 的解析。

解析顺序固定为：**显式参数 → 环境变量 → 仓库根目录 `.env` → 模块默认值**。
`.env` 与环境变量同名同写法（`AMR_API_KEY=sk-...`、`AMR_BASE_URL=https://...`、
`AMR_MODEL=gemini-4-carbon`）。改完不需要改代码，下一次调用即生效。

要换一家兼容 OpenAI 的端点，只写 `AMR_BASE_URL`；要换模型，只写 `AMR_MODEL`，
或在调用处用 `LLMConfig.replace(model=...)` / `LLMClient.with_model(...)`。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = ROOT / ".env"

DEFAULT_BASE_URL = "https://amr-link.open-design.ai/v1"
DEFAULT_MODEL = "gemini-4-carbon"
DEFAULT_TEMPERATURE = 1.0
DEFAULT_MAX_TOKENS = 6000
DEFAULT_TIMEOUT = 180.0

API_KEY_ENV = ("AMR_API_KEY", "API_KEY")
BASE_URL_ENV = ("AMR_BASE_URL", "AMR_API_BASE", "API_BASE_URL")
MODEL_ENV = ("AMR_MODEL", "AMR_GEN_MODEL")


class LLMConfigError(RuntimeError):
    """端点配置缺失或非法（没配 key、base_url 为空等）。"""


def parse_env_text(text: str) -> dict[str, str]:
    """把 `.env` 内容读成键值表；空行、注释、没有 `=` 的行都跳过，值去引号。"""
    values: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


@lru_cache(maxsize=8)
def _parse_env_file(path: str, mtime_ns: int) -> dict[str, str]:
    """按 path + mtime 缓存，`.env` 改过就重新解析。"""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    return parse_env_text(text)


def dotenv(path: Path | str | None = None) -> dict[str, str]:
    """读 `.env`；文件不存在或读不了都当空表，不报错。"""
    target = Path(path) if path else Path(ENV_FILE)
    try:
        mtime = target.stat().st_mtime_ns
    except OSError:
        return {}
    return _parse_env_file(str(target), mtime)


def setting(*names: str, default: str = "",
            dotenv_path: Path | str | None = None) -> str:
    """按 环境变量 → `.env` 取第一个非空值；都没有就返回 default。"""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    file_values = dotenv(dotenv_path)
    for name in names:
        value = file_values.get(name, "").strip()
        if value:
            return value
    return default


def resolve_api_key(explicit: str = "") -> str:
    """接口 key：显式参数 → 环境变量 → `.env`；都没有就抛 `LLMConfigError`。"""
    key = (explicit or "").strip() or setting(*API_KEY_ENV)
    if not key:
        raise LLMConfigError(
            "缺少 AMR_API_KEY：设置环境变量 AMR_API_KEY，或在仓库根目录 .env 里写一行 "
            "AMR_API_KEY=sk-..."
        )
    return key


def resolve_base_url(explicit: str = "") -> str:
    """接口地址：显式参数 → 环境变量 → `.env` → 模块默认值。"""
    return (explicit or "").strip() or setting(*BASE_URL_ENV, default=DEFAULT_BASE_URL)


def resolve_model(explicit: str = "") -> str:
    """模型名：显式参数 → 环境变量 → `.env` → 模块默认值。"""
    return (explicit or "").strip() or setting(*MODEL_ENV, default=DEFAULT_MODEL)


@dataclass(frozen=True)
class LLMConfig:
    """一次调用需要的端点参数。

    `base_url` / `model` / `api_key` 留空时由 `from_env` 按环境变量与 `.env` 补齐；
    其余字段是调用默认值，单次调用还可以再覆盖。`replace` 返回新配置，便于切模型、
    切 base 或临时改温度，不改原对象。
    """

    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    api_key: str = ""
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout: float = DEFAULT_TIMEOUT
    proxy: str = ""
    json_mode: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_env(cls, *, base_url: str = "", model: str = "", api_key: str = "",
                 **overrides: Any) -> "LLMConfig":
        """按 显式参数 → 环境变量 → `.env` → 默认值 组装配置。"""
        return cls(
            base_url=resolve_base_url(base_url),
            model=resolve_model(model),
            api_key=(api_key or "").strip() or setting(*API_KEY_ENV),
            **overrides,
        )

    def replace(self, **changes: Any) -> "LLMConfig":
        """生成新配置；值为 `None` 的字段保持原样，方便直接透传可选参数。"""
        clean = {key: value for key, value in changes.items() if value is not None}
        return replace(self, **clean)

    def require_key(self) -> str:
        if not self.api_key:
            raise LLMConfigError(
                "缺少 AMR_API_KEY：设置环境变量 AMR_API_KEY，或在仓库根目录 .env 里写一行 "
                "AMR_API_KEY=sk-..."
            )
        return self.api_key

    def summary(self) -> str:
        """一行说明当前端点与模型，供命令行打印。"""
        return f"{self.base_url} · {self.model}"
