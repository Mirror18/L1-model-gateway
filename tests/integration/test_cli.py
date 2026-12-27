"""CLI 子命令测试：check / keys / usage / costs / backends。"""
from __future__ import annotations

import json
from pathlib import Path

from gateway.__main__ import main
from tests.conftest import TEST_DB_URL, TEST_REDIS_URL, TEST_SCHEMA


def _write_cfg(tmp_path: Path) -> Path:
    cfg = tmp_path / "gateway.toml"
    cfg.write_text(
        f"""
[server]
database_url = "{TEST_DB_URL}"
db_schema = "{TEST_SCHEMA}"
redis_url = "{TEST_REDIS_URL}"
trace_dir = "{(tmp_path / 'traces').as_posix()}"
admin_token = "cli-admin"

[[backends]]
name = "l0-local"
type = "openai"
base_url = "http://127.0.0.1:8000/v1"
models = ["qwen3-0.6b"]
priority = 10
""",
        encoding="utf-8",
    )
    return cfg


def test_cli_check_and_backends_and_keys(tmp_path, capsys):
    cfg = _write_cfg(tmp_path)
    assert main(["check", "--config", str(cfg)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ok"
    assert out["seeded_backends"] == 1
    assert out["backends"][0]["name"] == "l0-local"

    assert main(["backends", "list", "--config", str(cfg)]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [b["name"] for b in listed["backends"]] == ["l0-local"]

    assert main(["keys", "create", "--config", str(cfg), "--tenant", "t1", "--rpm", "5"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["key"].startswith("sk-aic-")
    assert created["tenant"] == "t1" and created["rpm_limit"] == 5

    assert main(["keys", "list", "--config", str(cfg)]) == 0
    keys = json.loads(capsys.readouterr().out)["keys"]
    assert len(keys) == 1 and "key" not in keys[0]

    assert main(["keys", "revoke", "--config", str(cfg), created["id"]]) == 0
    revoked = json.loads(capsys.readouterr().out)
    assert revoked == {"id": created["id"], "status": "revoked"}
    assert main(["keys", "revoke", "--config", str(cfg), "key_missing"]) == 1


def test_cli_backends_set_and_usage_costs(tmp_path, capsys):
    cfg = _write_cfg(tmp_path)
    assert main(["check", "--config", str(cfg)]) == 0
    capsys.readouterr()

    backends_file = tmp_path / "backends.json"
    backends_file.write_text(
        json.dumps(
            [
                {
                    "name": "new",
                    "base_url": "http://127.0.0.1:9/v1",
                    "models": ["m"],
                    "model_map": {"m": "up"},
                    "priority": 1,
                }
            ]
        ),
        encoding="utf-8",
    )
    assert main(["backends", "set", "--config", str(cfg), str(backends_file)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [b["name"] for b in out["backends"]] == ["new"]
    assert out["backends"][0]["model_map"] == {"m": "up"}

    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps([{"name": "x", "base_url": "http://x/v1", "models": []}]))
    assert main(["backends", "set", "--config", str(cfg), str(bad_file)]) == 1
    capsys.readouterr()

    assert main(["usage", "--config", str(cfg), "--group-by", "backend"]) == 0
    usage = json.loads(capsys.readouterr().out)
    assert usage["summary"]["requests"] == 0 and usage["rows"] == []

    assert main(["costs", "--config", str(cfg)]) == 0
    costs = json.loads(capsys.readouterr().out)
    assert costs["total_cost_usd"] == 0.0 and costs["group_by"] == "day"


def test_cli_bad_config_path_returns_nonzero(tmp_path, capsys):
    assert main(["check", "--config", str(tmp_path / "missing.toml")]) == 1
    assert "配置文件不存在" in capsys.readouterr().err
