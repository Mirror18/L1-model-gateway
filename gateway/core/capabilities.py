"""模型能力聚合与路由辅助：/v1/models 元数据、embedding/rerank 候选筛选。"""
from __future__ import annotations

from typing import Any

from gateway.store.postgres import BackendRecord


def model_kind(backend: BackendRecord, model: str) -> str:
    """判断某后端上某模型的类型：chat（默认）/ embedding / rerank。"""
    kind = (backend.model_types or {}).get(model)
    if kind in ("chat", "embedding", "rerank"):
        return kind
    if model in backend.model_map and model in backend.model_types:
        return backend.model_types.get(model, "chat")
    # 未显式声明时按模型名启发式判断，避免老配置切换失败
    lowered = model.lower()
    if "embedding" in lowered or "embed" in lowered:
        return "embedding"
    if "rerank" in lowered:
        return "rerank"
    return "chat"


def models_payload(backends: list[BackendRecord]) -> list[dict[str, Any]]:
    """聚合并去重各后端的对外模型，附带 type / context_length / max_output_tokens。"""
    merged: dict[str, dict[str, Any]] = {}
    for backend in backends:
        if not backend.enabled:
            continue
        for model in backend.models:
            if model == "*":
                continue
            kind = model_kind(backend, model)
            entry = merged.get(model)
            if entry is None:
                entry = {
                    "id": model,
                    "object": "model",
                    "created": 1700000000,
                    "owned_by": "gateway",
                    "type": kind,
                }
                merged[model] = entry
            entry["type"] = entry.get("type") or kind
            if backend.context_window and not entry.get("context_length"):
                entry["context_length"] = backend.context_window
            if backend.max_output_tokens and not entry.get("max_output_tokens"):
                entry["max_output_tokens"] = backend.max_output_tokens
    return [merged[m] for m in sorted(merged)]


def candidates_by_kind(
    backends: list[BackendRecord],
    requested_model: str,
    kind: str,
) -> list[BackendRecord]:
    """按模型名与类型筛选 enabled 后端（priority 升序）。"""
    matched = [
        b
        for b in backends
        if b.enabled
        and (requested_model in b.models or "*" in b.models)
        and (kind == "chat" or model_kind(b, requested_model) == kind)
    ]
    matched.sort(key=lambda b: (b.priority, b.name))
    return matched


__all__ = ["model_kind", "models_payload", "candidates_by_kind"]
