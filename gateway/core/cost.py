"""成本计算：按后端单价（USD / 1M token）计算单次请求成本。"""
from __future__ import annotations


def compute_cost(
    prompt_tokens: int,
    completion_tokens: int,
    *,
    price_input_per_1m_usd: float,
    price_output_per_1m_usd: float,
) -> float:
    """返回美元成本，保留 8 位小数。"""
    cost = (
        max(0, prompt_tokens) * price_input_per_1m_usd
        + max(0, completion_tokens) * price_output_per_1m_usd
    ) / 1_000_000.0
    return round(cost, 8)
