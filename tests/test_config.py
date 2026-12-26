"""配置加载与校验测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from gateway.config import (
    BackendConfig,
    ConfigError,
    GatewayConfig,
    validate_backend,
    validate_config,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "docs" / "config.example.toml"


def test_load_example_toml():
    cfg = GatewayConfig.load(EXAMPLE)
    assert cfg.server.port == 8100
    assert cfg.server.db_path == "data/gateway.db"
    assert cfg.limits.default_reserve_tokens == 512
    assert cfg.limits.rpm_window_s == 60
    assert cfg.routing.allowed_fails == 3
    assert cfg.routing.max_attempts == 2
    names = [b.name for b in cfg.backends]
    assert names == ["l0-local", "ollama-local", "cloud-openai"]
    l0 = cfg.backends[0]
    assert l0.enabled and l0.models == ["qwen3-0.6b"]
    assert l0.base_url == "http://127.0.0.1:8000/v1"
    cloud = cfg.backends[2]
    assert cloud.api_key_env == "OPENAI_API_KEY"
    assert cloud.price_input_per_1m_usd == 0.15


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("AICODING_GATEWAY_HOST", "0.0.0.0")
    monkeypatch.setenv("AICODING_GATEWAY_PORT", "9100")
    monkeypatch.setenv("AICODING_GATEWAY_DB", "/tmp/x.db")
    monkeypatch.setenv("AICODING_TRACE_DIR", "/tmp/traces")
    monkeypatch.setenv("AICODING_ADMIN_TOKEN", "secret-admin")
    cfg = GatewayConfig.load(EXAMPLE)
    assert cfg.server.host == "0.0.0.0"
    assert cfg.server.port == 9100
    assert cfg.server.db_path == "/tmp/x.db"
    assert cfg.server.trace_dir == "/tmp/traces"
    assert cfg.server.admin_token == "secret-admin"


def test_default_config_when_no_file(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AICODING_GATEWAY_CONFIG", raising=False)
    cfg = GatewayConfig.load()
    assert cfg.source_path is None
    assert cfg.server.port == 8100
    assert cfg.backends == []


def test_missing_explicit_file_raises(tmp_path):
    with pytest.raises(ConfigError):
        GatewayConfig.load(tmp_path / "nope.toml")


def test_env_config_path(monkeypatch, tmp_path):
    monkeypatch.setenv("AICODING_GATEWAY_CONFIG", str(EXAMPLE))
    cfg = GatewayConfig.load()
    assert len(cfg.backends) == 3


def test_duplicate_backend_names_rejected():
    base = dict(
        name="a",
        base_url="http://127.0.0.1:1/v1",
        models=["m"],
    )
    with pytest.raises(ConfigError):
        GatewayConfig.from_dict({"backends": [base, base]})


def test_backend_validation():
    with pytest.raises(ConfigError):
        validate_backend(BackendConfig(name="x", base_url="ftp://x", models=["m"]))
    with pytest.raises(ConfigError):
        validate_backend(BackendConfig(name="x", base_url="http://x", models=[]))
    with pytest.raises(ConfigError):
        validate_backend(
            BackendConfig(
                name="x",
                base_url="http://x",
                models=["m"],
                model_map={"other": "up"},
            )
        )
    with pytest.raises(ConfigError):
        validate_backend(
            BackendConfig(
                name="x",
                base_url="http://x",
                models=["m"],
                price_input_per_1m_usd=-1,
            )
        )
    with pytest.raises(ConfigError):
        validate_backend(BackendConfig(name="x", type="azure", base_url="http://x", models=["m"]))


def test_valid_model_map_and_env_key_resolution(monkeypatch):
    monkeypatch.setenv("MY_BACKEND_KEY", "env-secret")
    b = BackendConfig(
        name="x",
        base_url="http://127.0.0.1:1/v1",
        models=["public-model"],
        model_map={"public-model": "upstream-model"},
        api_key_env="MY_BACKEND_KEY",
    )
    validate_backend(b)
    assert b.resolved_api_key() == "env-secret"


def test_invalid_limits_and_routing():
    with pytest.raises(ConfigError):
        GatewayConfig.from_dict({"limits": {"default_reserve_tokens": 0}})
    with pytest.raises(ConfigError):
        GatewayConfig.from_dict({"routing": {"max_attempts": 0}})
    with pytest.raises(ConfigError):
        GatewayConfig.from_dict({"server": {"port": 70000}})


def test_validate_config_ok():
    cfg = GatewayConfig(backends=[])
    validate_config(cfg)
