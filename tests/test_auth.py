"""API Key 鉴权测试。"""
from __future__ import annotations

import pytest

from gateway.core import auth
from gateway.store.sqlite import Store


@pytest.fixture()
def store(tmp_path):
    s = Store(str(tmp_path / "gateway.db"))
    s.init_schema()
    return s


def test_issue_verify_revoke(store):
    record, plaintext = auth.issue_key(
        store, tenant="t1", name="dev", rpm_limit=10, daily_token_quota=500
    )
    assert plaintext.startswith("sk-aic-") and len(plaintext) == len("sk-aic-") + 32
    assert record.prefix == plaintext[:12]
    assert record.key_hash == auth.hash_key(plaintext)
    assert record.key_hash != plaintext

    # 明文不落库
    rows = store.list_keys()
    assert plaintext not in str([k.public_dict() for k in rows])

    verified = auth.verify_key(store, plaintext)
    assert verified is not None and verified.id == record.id and verified.tenant == "t1"

    assert auth.verify_key(store, "sk-aic-" + "0" * 32) is None
    assert auth.verify_key(store, None) is None
    assert auth.verify_key(store, "not-a-key") is None

    assert auth.revoke_key(store, record.id) is True
    assert auth.verify_key(store, plaintext) is None  # 吊销立即生效
    assert auth.revoke_key(store, "key_missing") is False


def test_issue_key_requires_tenant(store):
    with pytest.raises(ValueError):
        auth.issue_key(store, tenant="")


def test_parse_bearer():
    assert auth.parse_bearer("Bearer abc") == "abc"
    assert auth.parse_bearer("bearer  abc ") == "abc"
    assert auth.parse_bearer("Basic abc") is None
    assert auth.parse_bearer("Bearer") is None
    assert auth.parse_bearer(None) is None
