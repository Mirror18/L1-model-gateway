"""L1 数据面平台 JWT 兼容测试（不依赖外部服务）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from gateway.core import auth


def make_jwt(secret: str, *, sub: str = "admin", tenant: str = "default", exp: int | None = None) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"sub": sub, "tenant_id": tenant, "roles": ["admin"], "exp": exp or int(time.time()) + 3600}
    b64 = lambda obj: base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode().rstrip("=")
    signing = f"{b64(header)}.{b64(payload)}"
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), signing.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return f"{signing}.{sig}"


class FakeStore:
    def get_key_by_hash(self, key_hash: str):
        return None


def test_verify_key_rejects_jwt_when_secret_not_configured():
    token = make_jwt("platform-secret")
    assert auth.verify_key(FakeStore(), token) is None
    assert auth.verify_key(FakeStore(), token, jwt_secret="") is None


def test_verify_key_accepts_valid_platform_jwt():
    token = make_jwt("platform-secret", sub="alice", tenant="t1")
    rec = auth.verify_key(FakeStore(), token, jwt_secret="platform-secret")
    assert rec is not None
    assert rec.id == "jwt:alice"
    assert rec.tenant == "t1"
    assert rec.status == "active"
    assert rec.rpm_limit == 600


def test_verify_key_rejects_invalid_signature_and_expired():
    token = make_jwt("wrong-secret")
    assert auth.verify_key(FakeStore(), token, jwt_secret="platform-secret") is None
    expired = make_jwt("platform-secret", exp=int(time.time()) - 10)
    assert auth.verify_key(FakeStore(), expired, jwt_secret="platform-secret") is None


def test_verify_key_still_accepts_sk_aic_key(monkeypatch):
    from gateway.store.postgres import ApiKeyRecord

    class KeyStore:
        def get_key_by_hash(self, key_hash: str):
            if key_hash == auth.hash_key("sk-aic-1234567890abcdef1234567890abcdef"):
                return ApiKeyRecord(
                    id="key_1", key_hash=key_hash, prefix="sk-aic-123456", tenant="default",
                    name="real-key", rpm_limit=30, status="active",
                )
            return None

    rec = auth.verify_key(KeyStore(), "sk-aic-1234567890abcdef1234567890abcdef", jwt_secret="platform-secret")
    assert rec is not None and rec.id == "key_1" and rec.rpm_limit == 30
