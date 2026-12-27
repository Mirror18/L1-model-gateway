"""内置渠道模板（自包含主流商业模型与本地 L0 引擎预设）。

前端「渠道管理」通过 GET /admin/backend-presets 拉取模板，填表后 POST /admin/backends 写入 DB；
也可直接把模板复制进 gateway.toml 的 [[backends]] 作为出厂配置。
"""
from __future__ import annotations

import os
from typing import Any


def _preset(
    *,
    preset_id: str,
    label: str,
    provider: str,
    type: str,
    base_url: str,
    models: list[str],
    api_key_env: str = "",
    model_map: dict[str, str] | None = None,
    priority: int = 30,
    weight: int = 1,
    price_input_per_1m_usd: float = 0.0,
    price_output_per_1m_usd: float = 0.0,
    enabled: bool = False,
    timeout_s: float = 60.0,
    notes: str = "",
) -> dict[str, Any]:
    return {
        "preset_id": preset_id,
        "label": label,
        "provider": provider,
        "name": preset_id,
        "type": type,
        "base_url": base_url,
        "api_key": "",
        "api_key_env": api_key_env,
        "models": list(models),
        "model_map": dict(model_map or {}),
        "priority": priority,
        "weight": weight,
        "timeout_s": timeout_s,
        "price_input_per_1m_usd": price_input_per_1m_usd,
        "price_output_per_1m_usd": price_output_per_1m_usd,
        "enabled": enabled,
        "notes": notes,
    }


# 顺序即展示顺序：本地 L0 置顶，其次主流商业模型与通用中转模板
# 注意：所有预设默认 enabled=False，L1 可脱离 L0 独立启动；
# 仅当部署侧显式配置（如 scripts/up.sh 启用 l0-local 渠道）时才连接本地推理引擎。
BACKEND_PRESETS: list[dict[str, Any]] = [
    _preset(
        preset_id="l0-local",
        label="本地自研 L0 推理引擎",
        provider="L0",
        type="l0",
        base_url=os.environ.get("AICODING_L0_URL", "http://127.0.0.1:8000/v1"),
        models=["qwen3-0.6b"],
        priority=10,
        enabled=False,
        timeout_s=120.0,
        notes="本地 Qwen3-0.6B 推理引擎（默认关闭，设置 AICODING_L0_URL 或启用渠道后生效）。",
    ),
    _preset(
        preset_id="deepseek",
        label="DeepSeek",
        provider="DeepSeek",
        type="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        models=["deepseek-chat", "deepseek-reasoner", "deepseek-v3"],
        model_map={"deepseek-v3": "deepseek-chat"},
        priority=20,
        price_input_per_1m_usd=0.27,
        price_output_per_1m_usd=1.10,
        notes="模型映射示例：对外 deepseek-v3 重写为上游 deepseek-chat。",
    ),
    _preset(
        preset_id="openai",
        label="OpenAI",
        provider="OpenAI",
        type="openai",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        models=["gpt-4o-mini", "gpt-4o"],
        priority=30,
        price_input_per_1m_usd=0.15,
        price_output_per_1m_usd=0.60,
        notes="官方 OpenAI 兼容接口；需配置 OPENAI_API_KEY。",
    ),
    _preset(
        preset_id="anthropic",
        label="Anthropic Claude",
        provider="Anthropic",
        type="anthropic",
        base_url="https://api.anthropic.com",
        api_key_env="ANTHROPIC_API_KEY",
        models=["claude-3-5-sonnet-20241022", "claude-3-5-haiku-20241022"],
        priority=30,
        price_input_per_1m_usd=3.0,
        price_output_per_1m_usd=15.0,
        notes="原生 Messages API（网关内部转换为 OpenAI 协议）。",
    ),
    _preset(
        preset_id="gemini",
        label="Google Gemini",
        provider="Gemini",
        type="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key_env="GEMINI_API_KEY",
        models=["gemini-1.5-flash", "gemini-1.5-pro"],
        priority=30,
        price_input_per_1m_usd=0.075,
        price_output_per_1m_usd=0.30,
        notes="使用 Gemini 官方 OpenAI 兼容入口。",
    ),
    _preset(
        preset_id="openai-compat",
        label="OpenAI 兼容中转（One API / LiteLLM 等）",
        provider="OpenAI-Compatible",
        type="openai_compat",
        base_url="https://your-relay.example.com/v1",
        api_key_env="OPENAI_COMPAT_API_KEY",
        models=["*"],
        priority=40,
        notes="通用中转模板：填 Base URL、API Key 与模型列表即可接入。",
    ),
]


def preset_by_id(preset_id: str) -> dict[str, Any] | None:
    """按 preset_id 查模板。"""
    for item in BACKEND_PRESETS:
        if item["preset_id"] == preset_id:
            return dict(item)
    return None
