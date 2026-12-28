"""API Key 鉴权：签发、哈希校验、吊销（Key 绑定租户，明文只出现一次）。

同时支持平台 JWT（经 api-gateway 登录后签发的 HS256 令牌）兼容数据面：
JWT 仅用于身份识别与归属，不替代 sk-aic- Key 的限流/配额资产；
通过 `AICODING_L1_JWT_SECRET` 开启，默认关闭以保持独立运行的严格 Key 鉴权。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets

from gateway.store.postgres import ApiKeyRecord, Store, utc_now_iso

KEY_PREFIX = "sk-aic-"


def parse_jwt_claims(token: str, secret: str) -> dict | None:
    """校验 HS256 JWT 签名与 exp，返回 claims；非法或过期返回 None（仅标准库实现）。"""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_b64, payload_b64, sig_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    try:
        header = json.loads(base64.urlsafe_b64decode(header_b64 + "=" * (-len(header_b64) % 4)))
        if header.get("alg") != "HS256":
            return None
        expected = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual = base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4))
        if not hmac.compare_digest(expected, actual):
            return None
        claims = json.loads(base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4)))
    except (ValueError, UnicodeError, TypeError):
        return None
    exp = claims.get("exp")
    if exp is not None:
        try:
            if float(exp) <= __import__("time").time():
                return None
        except (TypeError, ValueError):
            return None
    return claims if isinstance(claims, dict) else None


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


def ensure_initial_key(store: Store, plaintext: str | None, *, tenant: str = "default",
                       name: str = "initial") -> ApiKeyRecord | None:
    """首次运行初始化 API Key：仅当 api_keys 为空时写入给定明文 Key（只落 SHA-256 摘要）。"""
    if not plaintext:
        return None
    if store.count_keys() > 0:
        return None
    if not plaintext.startswith(KEY_PREFIX):
        raise ValueError(f"初始 API Key 必须以 {KEY_PREFIX} 开头")
    record = ApiKeyRecord(
        id=f"key_init_{secrets.token_hex(6)}",
        key_hash=hash_key(plaintext),
        prefix=plaintext[:12],
        tenant=tenant,
        name=name,
        status="active",
        # 初始开发 Key 服务 L4 入库/检索批量嵌入，60 rpm 会在首次建索引即 429；与平台 JWT 虚拟 Key 同口径
        rpm_limit=600,
        daily_token_quota=10_000_000,
        created_at=utc_now_iso(),
    )
    store.create_key(record)
    return record


def verify_key(
    store: Store,
    plaintext: str | None,
    *,
    jwt_secret: str = "",
) -> ApiKeyRecord | None:
    """实时查库校验 Key：无记录或已吊销返回 None（不缓存，吊销立即生效）。

    若设置 jwt_secret 且令牌为平台签发 JWT，则映射为受控的虚拟 Key 记录，
    使数据面可直接消费登录态；虚拟 Key 不落库、不参与 Key 资产管理，
    限流/配额使用平台默认宽松口径，避免干扰真实 sk-aic- Key 账本。
    """
    if not plaintext:
        return None
    if plaintext.startswith(KEY_PREFIX):
        record = store.get_key_by_hash(hash_key(plaintext))
        if record is None or record.status != "active":
            return None
        return record
    if jwt_secret:
        claims = parse_jwt_claims(plaintext, jwt_secret)
        if claims is not None and claims.get("sub"):
            return ApiKeyRecord(
                id=f"jwt:{claims['sub']}",
                key_hash="",
                prefix="jwt",
                tenant=str(claims.get("tenant_id") or "default"),
                name=f"platform-jwt:{claims['sub']}",
                rpm_limit=600,
                tpm_limit=0,
                daily_token_quota=10_000_000,
                daily_cost_budget_usd=0.0,
                status="active",
                created_at=utc_now_iso(),
            )
    return None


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
