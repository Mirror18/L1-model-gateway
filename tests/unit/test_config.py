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

EXAMPLE = Path(__file__).resolve().parents[2] / "docs" / "config.example.toml"


def test_load_example_toml():
    cfg = GatewayConfig.load(EXAMPLE)
    assert cfg.server.port == 8100
    assert cfg.server.database_url.startswith("postgresql://")
    assert cfg.server.db_schema == "l1"
    assert cfg.server.redis_url.startswith("redis://")
    assert cfg.limits.default_reserve_tokens == 512
    assert cfg.limits.rpm_window_s == 60
    assert cfg.routing.allowed_fails == 3
    assert cfg.routing.max_attempts == 2
    names = [b.name for b in cfg.backends]
    assert names == [
        "l0-local", "deepseek", "openai", "anthropic", "gemini", "openai-compat",
    ]
    l0 = cfg.backends[0]
    # L1 出厂不启用任何渠道，保证可脱离 L0 独立启动
    assert not l0.enabled and l0.models == ["qwen3-0.6b"]
    assert l0.base_url == "http://127.0.0.1:8000/v1" and l0.type == "l0"
    deepseek = cfg.backends[1]
    assert deepseek.model_map == {"deepseek-v3": "deepseek-chat"}
    openai = cfg.backends[2]
    assert openai.api_key_env == "OPENAI_API_KEY"
    assert openai.price_input_per_1m_usd == 0.15 and openai.type == "openai"
    assert cfg.backends[3].type == "anthropic"
    assert cfg.backends[4].type == "gemini"
    assert cfg.backends[5].type == "openai_compat"
    assert all(b.weight == 1 for b in cfg.backends)


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("AICODING_GATEWAY_HOST", "0.0.0.0")
    monkeypatch.setenv("AICODING_GATEWAY_PORT", "9100")
    monkeypatch.setenv("AICODING_L1_DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    monkeypatch.setenv("AICODING_L1_DB_SCHEMA", "l1_x")
    monkeypatch.setenv("AICODING_REDIS_URL", "redis://localhost:6379/2")
    monkeypatch.setenv("AICODING_TRACE_DIR", "/tmp/traces")
    monkeypatch.setenv("AICODING_ADMIN_TOKEN", "secret-admin")
    cfg = GatewayConfig.load(EXAMPLE)
    assert cfg.server.host == "0.0.0.0"
    assert cfg.server.port == 9100
    assert cfg.server.database_url == "postgresql://u:p@localhost:5432/db"
    assert cfg.server.db_schema == "l1_x"
    assert cfg.server.redis_url == "redis://localhost:6379/2"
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
    assert len(cfg.backends) == 6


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


def test_dotenv_file_provides_local_fallback():
    """层根目录 .env 存在并包含数据库/Redis/Trace 默认兜底配置。"""
    from gateway.config import _dotenv_values

    env_file = Path(__file__).resolve().parents[2] / ".env"
    assert env_file.is_file()
    values = _dotenv_values()
    assert values["AICODING_L1_DATABASE_URL"].startswith(("postgresql://", "postgres://"))
    assert values["AICODING_L1_DB_SCHEMA"] == "l1"
    assert values["AICODING_REDIS_URL"].startswith("redis://")
