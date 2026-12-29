"""对话消息 token 粗估（纯函数，供 API 层请求前硬约束拦截）。"""

from __future__ import annotations

from typing import Any


def estimate_messages_tokens(messages: Any) -> int:
    """粗略估算对话消息的 token 数（字符/4 + 每条损耗）。"""
    if not isinstance(messages, list):
        return 0
    chars = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            chars += sum(
                len(part.get("text", "")) if isinstance(part, dict) else len(str(part))
                for part in content
            )
    return (chars + 3) // 4 + 4 * len(messages)
