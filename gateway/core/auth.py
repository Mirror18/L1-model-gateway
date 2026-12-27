"""API Key 鉴权：签发、哈希校验、吊销（Key 绑定租户，明文只出现一次）。"""
from __future__ import annotations

import hashlib
import secrets

from gateway.store.postgres import ApiKeyRecord, Store, utc_now_iso

KEY_PREFIX = "sk-aic-"


def generate_plaintext_key() -> str:
    """生成 Key 明文：sk-aic-<32 hex>。"""
    return f"{KEY_PREFIX}{secrets.token_hex(16)}"


def hash_key(plaintext: str) -> str:
    """Key 明文的 SHA-256 十六进制摘要（DB 只存这个）。"""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def issue_key(
    store: Store,
    *,
    tenant: str,
    name: str = "",
    rpm_limit: int = 60,
    tpm_limit: int = 0,
    daily_token_quota: int = 1_000_000,
    daily_cost_budget_usd: float = 0.0,
) -> tuple[ApiKeyRecord, str]:
    """签发新 Key，返回 (记录, 明文)；明文只在此处出现一次。"""
    if not tenant:
        raise ValueError("tenant 不能为空")
    plaintext = generate_plaintext_key()
    record = ApiKeyRecord(
        id=f"key_{secrets.token_hex(6)}",
        key_hash=hash_key(plaintext),
        prefix=plaintext[:12],
        tenant=tenant,
        name=name,
        rpm_limit=rpm_limit,
        tpm_limit=tpm_limit,
        daily_token_quota=daily_token_quota,
        daily_cost_budget_usd=daily_cost_budget_usd,
        status="active",
        created_at=utc_now_iso(),
    )
    store.create_key(record)
    return record, plaintext


def verify_key(store: Store, plaintext: str | None) -> ApiKeyRecord | None:
    """实时查库校验 Key：无记录或已吊销返回 None（不缓存，吊销立即生效）。"""
    if not plaintext or not plaintext.startswith(KEY_PREFIX):
        return None
    record = store.get_key_by_hash(hash_key(plaintext))
    if record is None or record.status != "active":
        return None
    return record


def revoke_key(store: Store, key_id: str) -> bool:
    """吊销 Key；不存在返回 False。"""
    return store.revoke_key(key_id)


def parse_bearer(header: str | None) -> str | None:
    """从 Authorization 头解析 Bearer 令牌。"""
    if not header:
        return None
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None
